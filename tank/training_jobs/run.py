"""Submit explicitly, estimate by live HF hardware price, reconcile billed receipts.

No production DB credential is ever sent to a GPU job. Shared training runs on
the US box; the Zenas-only run stays with its source and holdout rows on ZA.
"""
from __future__ import annotations
import argparse
import asyncio
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import uuid

if __package__:
    from .budget import PER_DAY, PER_RUN, money, spent
else:
    # The isolated HF client is launched as training_jobs/run.py.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from budget import PER_DAY, PER_RUN, money, spent


PLATFORM = uuid.UUID('00000000-0000-0000-0000-000000000001')
HARDWARE = frozenset({'a10g-small', 'a10g-large'})  # Legacy, unbundled jobs


def training_hardware(agent: str, prepared: dict | None = None, requested: str | None = None) -> str:
    if agent == 'opli' and prepared is not None:
        approved = prepared['coding']['selection']['hardware']
        if requested and requested != approved:
            raise ValueError('Hardware differs from the coding bundle fit evidence')
        return approved
    if agent not in ('', 'zenas', 'base', 'tiger', 'opli'):
        raise ValueError('Unsupported training agent')
    if not prepared and requested and requested not in HARDWARE:
        raise ValueError('Unsupported hardware for an unbundled training job')
    return requested or 'a10g-small'


def estimate(rate: Decimal, minutes: int, cap: Decimal) -> Decimal:
    if not rate.is_finite() or not cap.is_finite() or rate <= 0 or cap <= 0 or minutes <= 0:
        raise ValueError('Invalid budget')
    amount = rate * minutes
    if amount > cap:
        raise ValueError('Estimated training cost exceeds HF_TRAIN_MAX_USD')
    return amount


def public_quote(flavor: str, minutes: int) -> dict:
    """Read the public HF Jobs price book. A quote never creates a repo or job."""
    from huggingface_hub import HfApi
    hardware = next((h for h in HfApi(token=False).list_jobs_hardware(token=False) if h.name == flavor), None)
    if hardware is None or hardware.unit_label != 'minute' or minutes <= 0:
        raise ValueError('Unknown hardware or invalid quote duration')
    rate = Decimal(hardware.unit_cost_micro_usd) / 1_000_000
    accelerator = hardware.accelerator
    return dict(hardware=flavor, cpu=hardware.cpu, ram=hardware.ram,
                gpu=accelerator.model if accelerator else None,
                gpu_count=int(accelerator.quantity) if accelerator else 0,
                total_vram=accelerator.vram if accelerator else None,
                usd_per_minute=str(rate), minutes=minutes, compute_ceiling_usd=str(rate * minutes),
                source='https://huggingface.co/api/jobs/hardware', submitted=False)


def validate_name(value: str) -> str:
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}', value):
        raise ValueError('Invalid repository name')
    return value


async def link_snapshot_batches(conn, job_id: str, model_repo: str, day: str, *, agent: str = "") -> None:
    """Remember which batches this shared model was trained on."""
    if not day:
        return
    rows = await conn.fetch(
        """SELECT batch_id, region FROM tank.training_snapshot_batches
        WHERE tenant_id=$1 AND day=$2 AND ($3='' OR agent=$3)""",
        PLATFORM, date.fromisoformat(day), agent,
    )
    for row in rows:
        await conn.execute(
            """INSERT INTO tank.training_job_batches (tenant_id, job_id, model_repo, batch_id, region)
            VALUES ($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING""",
            PLATFORM, job_id, model_repo, row["batch_id"], row["region"],
        )


async def record_receipt(conn, job_id: str, actual: Decimal, evaluation: dict | None = None):
    """Append the provider's final billed amount once, including failed jobs."""
    if not actual.is_finite() or actual < 0:
        raise ValueError('Invalid billed amount')
    async with conn.transaction():
        row = await conn.fetchrow('SELECT * FROM tank.training_jobs WHERE id=$1 AND tenant_id=$2 FOR UPDATE', job_id, PLATFORM)
        if not row:
            raise ValueError('Unknown training job')
        if row['ledger_id']:
            if Decimal(row['actual_usd']) != actual:
                raise ValueError('Receipt conflicts with recorded bill')
            return row['ledger_id']
        model_id = row['model_repo'].rsplit('/', 1)[-1]
        if model_id.startswith('tervor-'):
            if evaluation is not None and evaluation.get('method') != 'tervor_gold_pending':
                raise ValueError('Tervor quality reports must come from Tank evaluation')
            evaluation = None
        if evaluation is not None and evaluation.get('method') == 'exact_price_fields':
            n, passed = evaluation.get('n'), evaluation.get('passed')
            if (not row['model_repo'].split('/')[-1].startswith('tervory-own-tiger-')
                    or type(n) is not int or type(passed) is not int or n <= 0 or not 0 <= passed <= n
                    or evaluation.get('gold_holdout') is not True
                    or evaluation.get('agreement') != passed / n
                    or evaluation.get('eligible') is not (passed == n)):
                raise ValueError('Invalid Tiger holdout evaluation')
            # Its artifact retains the gate result. No legal policy, model route,
            # serving endpoint or automatic promotion is changed by a Tiger bill.
            evaluation = None
        elif evaluation is not None and row['model_repo'].split('/')[-1].startswith('tervory-own-tiger-'):
            raise ValueError('Invalid Tiger holdout evaluation')
        if evaluation is not None:
            n = int(evaluation.get('n', 0))
            passed = int(evaluation.get('passed', -1))
            agreement = evaluation.get('agreement')
            if (evaluation.get('gold_holdout') is not True or evaluation.get('method') != 'exact_outcome'
                    or n < 0 or passed < 0 or passed > n or agreement != (passed / n if n else 0.0)):
                raise ValueError('Invalid holdout evaluation')
            await conn.execute("""INSERT INTO tank.policy
                (task_type,rung,model,priority,cache_scope,max_tokens_out,eval_threshold,
                 candidate_model,shadow_rate,min_shadow_samples,max_reject_rate,auto_promote)
                VALUES ('zenas.reasoning',1,'luna','interactive','region',4096,.99,
                        'tervory-own-zenas-za',0,200,.05,false)
                ON CONFLICT DO NOTHING""")
            await conn.execute("""UPDATE tank.policy
                SET candidate_model='tervory-own-zenas-za', shadow_rate=0,
                    eval_threshold=GREATEST(eval_threshold,.99),
                    min_shadow_samples=GREATEST(min_shadow_samples,200), auto_promote=false
                WHERE task_type='zenas.reasoning' AND tenant_id IS NULL""")
            for item in evaluation.get('rows', []):
                await conn.execute("""INSERT INTO tank.shadow
                    (ledger_id,tenant_id,task_type,primary_model,candidate_model,
                     primary_content,candidate_content,agreement,method)
                    VALUES (gen_random_uuid(),$1,'zenas.reasoning','court-order',
                            'tervory-own-zenas-za','',$2,$3,'exact_outcome')""",
                    PLATFORM, str(item.get('predicted') or ''), 1 if item.get('passed') is True else 0)
        ident = await conn.fetchval("""INSERT INTO tank.ledger
            (tenant_id,region,agent,task_type,model,priority,cost_usd,outcome)
            VALUES ($1,$2,'tank','training.lora',$3,'batch',$4,'delivered') RETURNING id""",
            PLATFORM, row['region'], model_id if model_id.startswith('tervor-') else row['model_repo'], actual)
        await conn.execute('UPDATE tank.training_jobs SET actual_usd=$3,ledger_id=$4 WHERE id=$1 AND tenant_id=$2', job_id, PLATFORM, actual, ident)
        return ident


def configured_base(agent, version=''):
    base = os.environ.get('HF_TRAIN_BASE_MODEL', '').strip()
    revision = os.environ.get('HF_TRAIN_BASE_REVISION', '').strip()
    if agent != 'opli' and not base and not revision and version:
        # Lite and Core train on their founder-confirmed pins (tervor_base) when no override is set.
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import tervor_base
        pinned = tervor_base.for_version(version)
        if pinned is not None and pinned is not tervor_base.QWEN38_27B:
            return pinned.model, pinned.revision
    if agent == 'opli' and base and revision:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import tervor_base
        chosen = tervor_base.code_base()
        return chosen.model, chosen.revision
    return base, revision


def prepare_bundle(args, agent):
    if agent == 'opli' and not (args.receipt or getattr(args, 'job_id', '')):
        if __package__:
            from .coding import prepare
        else:
            import sys
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from training_jobs.coding import prepare
        return prepare(args)
    if not getattr(args, 'bundle', None):
        return None, None
    if __package__:
        from .round_one import bundle
    else:
        from round_one import bundle
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import tervor_registry
    source = Path(args.bundle)
    if source.is_symlink() or source.stat().st_size > 256 * 1024 * 1024:
        raise ValueError('Invalid training bundle file')
    supplied = json.loads(source.read_text())
    prepared = bundle(PLATFORM, agent, supplied['training']['rows'], supplied['gold'])
    if supplied != prepared:
        raise ValueError('Training bundle integrity check failed')
    # The same base the job trains on: the override when set, else the version's pin.
    base_model, base_revision = ((os.environ['HF_TRAIN_BASE_MODEL'], os.environ['HF_TRAIN_BASE_REVISION'])
                                 if agent == 'opli' else configured_base(agent, args.model_version or ''))
    metadata = tervor_registry.manifest(version=args.model_version, product=agent,
        trained_on=args.day, data_hashes=[prepared['training']['sha256'], prepared['gold']['sha256']],
        model_card={'source': base_model, 'licence': 'unknown; counsel decides',
            'base': base_model, 'base_revision': base_revision},
        scores={}, rung='own-trained')
    return prepared, metadata


async def check_database_holdouts(conn, prepared, agent, region):
    if prepared is None:
        return
    from training_jobs import tervor_dataset
    from training_jobs import tervor_gold
    forbidden = await tervor_gold.forbidden_inputs(conn, PLATFORM, region)
    tervor_dataset.build(PLATFORM, agent, prepared['training']['rows'], gold_inputs=forbidden)
    if agent == 'opli':
        tervor_dataset.build(PLATFORM, agent, prepared['coding']['validation']['rows'], gold_inputs=forbidden)


def ensure_jobs_client():
    """Only once the command is valid and about to reach Hugging Face: run it on the pinned
    Jobs client (hf_jobs_runtime.py). Bad arguments still exit 2 and missing settings still
    report themselves first. Imported (Tank's tests, the SDK probe), run.py never moves."""
    if __name__ != '__main__':
        return
    if __package__:
        from .hf_jobs_runtime import ensure_jobs_runtime
    else:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from hf_jobs_runtime import ensure_jobs_runtime
    ensure_jobs_runtime(__file__)


async def run(args):
    if getattr(args, 'dry_run', False) and (args.submit or args.receipt or getattr(args, 'job_id', '')):
        raise ValueError('Dry run cannot submit a job or record a receipt')
    dry_run = getattr(args, 'dry_run', False)
    if dry_run and getattr(args, 'agent', '') == 'opli':
        if __package__:
            from .coding import dry_run as coding_dry_run
        else:
            import sys
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from training_jobs.coding import dry_run as coding_dry_run
        return coding_dry_run(getattr(args, 'bundle', None), version=args.model_version or 'tervor-code-1.0',
            day=args.day or '2026-11-08', region=os.environ.get('TANK_REGION', 'us-east'))
    names = ['HF_ORG', 'HF_TOKEN']
    if (dry_run and (getattr(args, 'agent', '') == 'tiger' or getattr(args, 'bundle', None))) or args.submit or args.receipt or getattr(args, 'job_id', ''):
        names.append('DATABASE_URL')
    missing = [name for name in names if not os.environ.get(name, '').strip()]
    if missing:
        if getattr(args, 'agent', '') == 'tiger':
            return {'status': 'not_configured', 'settings': missing}
        return {'status': 'unconfigured', 'missing_settings': missing,
                'message': 'Missing settings: ' + ', '.join(missing)}
    if args.submit or dry_run:
        base_model, base_revision = configured_base(getattr(args, 'agent', ''), getattr(args, 'model_version', '') or '')
        missing = [name for name, value in (('HF_TRAIN_BASE_MODEL', base_model), ('HF_TRAIN_BASE_REVISION', base_revision))
                   if not value]
        if missing:
            return {'status': 'not_configured', 'settings': missing}
        if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*', base_model)
                or not re.fullmatch('[a-f0-9]{40}', base_revision)):
            raise ValueError('Training requires an explicit base model and immutable revision')
    if not (args.receipt or getattr(args, 'job_id', '')) and not os.environ.get('HF_TRAIN_MAX_USD', '').strip():
        return {'status': 'not_configured', 'settings': ['HF_TRAIN_MAX_USD']}
    ensure_jobs_client()
    import asyncpg
    from huggingface_hub import HfApi
    agent = getattr(args, 'agent', '')
    region = os.environ.get('TANK_REGION', 'us-east')
    if region != 'us-east' and not (region == 'za' and agent == 'zenas'):
        raise ValueError('Submit and reconcile training from the US box')
    prepared, metadata = prepare_bundle(args, agent)
    org = validate_name(os.environ['HF_ORG'])
    api = HfApi(token=os.environ['HF_TOKEN'])
    if args.receipt:
        receipt = json.loads(Path(args.receipt).read_text())
        job_id = validate_name(receipt['job_id'])
        job = api.inspect_job(job_id=job_id, namespace=org)
        if job.status.stage not in ('COMPLETED', 'ERROR', 'CANCELED', 'DELETED'):
            raise ValueError('Job has not finished')
        if receipt.get('currency') != 'USD' or receipt.get('namespace') != org:
            raise ValueError('Receipt scope does not match')
        conn = await asyncpg.connect(os.environ['DATABASE_URL'])
        try:
            await record_receipt(conn, job_id, Decimal(str(receipt['billed_usd'])))
        finally:
            await conn.close()
        print('Billed cost recorded')
        return {'status': 'complete', 'name': job_id, 'cost_usd': Decimal(str(receipt['billed_usd']))}
    if getattr(args, 'job_id', ''):
        job_id = validate_name(args.job_id)
        job = api.inspect_job(job_id=job_id, namespace=org)
        if job.status.stage not in ('COMPLETED', 'ERROR', 'CANCELED', 'DELETED'):
            return {'status': 'job has not finished'}
        conn = await asyncpg.connect(os.environ['DATABASE_URL'])
        try:
            stored = await conn.fetchrow(
                'SELECT model_repo FROM tank.training_jobs WHERE id=$1 AND tenant_id=$2', job_id, PLATFORM,
            )
            if not stored:
                raise ValueError('Unknown training job')
            from huggingface_hub import hf_hub_download
            evaluation_path = hf_hub_download(repo_id=stored['model_repo'], filename='holdout.json')
            evaluation = json.loads(Path(evaluation_path).read_text())
            ledger_id = await record_receipt(conn, job_id, Decimal(args.billed_usd), evaluation)
        finally:
            await conn.close()
        return {'status': 'complete', 'name': job_id, 'cost_usd': Decimal(args.billed_usd),
                'ledger_id': str(ledger_id)}
    tiger_revision = ''
    if agent == 'tiger' and not getattr(args, 'bundle', None):
        from train import tiger_data
        tiger_revision = api.dataset_info(f'{org}/tervory-public-tiger').sha
        tiger_rows, tiger_held = tiger_data(api, org, args.day, revision=tiger_revision)
    flavor = training_hardware(agent, prepared, getattr(args, 'hardware', None))
    hardware = next((h for h in api.list_jobs_hardware() if h.name == flavor), None)
    if hardware is None:
        raise ValueError('Training hardware is absent from the HF Jobs catalog')
    if getattr(args, 'hardware', None) and not getattr(hardware, 'accelerator', None):
        raise ValueError('Training requires a GPU hardware flavor')
    if agent == 'opli':
        import tervor_base
        accelerator = hardware.accelerator
        memory = re.fullmatch(r'(\d+(?:\.\d+)?) GB', accelerator.vram) if accelerator else None
        base = tervor_base.by_model(metadata['model_card']['base'])
        if (not memory or accelerator.type != 'gpu'
                or Decimal(memory[1]) * 10**9 <= 2 * base.parameters * int(accelerator.quantity)):
            raise ValueError('A single GPU must fit the BF16 checkpoint plus training overhead')
    if hardware.unit_label != 'minute':
        raise ValueError('Unknown billing unit')
    amount = estimate(Decimal(hardware.unit_cost_micro_usd) / 1_000_000, args.minutes,
                      Decimal(os.environ['HF_TRAIN_MAX_USD']))
    print(f'Maximum estimated compute cost: USD {amount:.4f}')
    if not args.submit:
        result = {'status': 'ready', 'cost_usd': amount, 'hardware': flavor}
        if dry_run and agent == 'tiger' and not getattr(args, 'bundle', None):
            conn = await asyncpg.connect(os.environ['DATABASE_URL'])
            try:
                if await conn.fetchval('SELECT EXISTS (SELECT 1 FROM tank.training_jobs WHERE tenant_id=$1 AND ledger_id IS NULL)', PLATFORM):
                    raise ValueError('Reconcile the previous training job before submitting another')
            finally:
                await conn.close()
            result['dry_run'] = True
            if agent == 'tiger':
                result.update(dataset=f'{org}/tervory-public-tiger', revision=tiger_revision,
                              training_rows=len(tiger_rows), holdout_rows=len(tiger_held),
                              model=os.environ['HF_TRAIN_BASE_MODEL'], context_length=4096,
                              output_prefix=f'{org}/tervory-own-tiger-',
                              artifacts=['evaluation.json', 'holdout.json'], eval_gate='exact_price_fields')
        if prepared is not None:
            conn = await asyncpg.connect(os.environ['DATABASE_URL'])
            try:
                await check_database_holdouts(conn, prepared, agent, region)
                if await conn.fetchval('SELECT EXISTS (SELECT 1 FROM tank.training_jobs WHERE tenant_id=$1 AND ledger_id IS NULL)', PLATFORM):
                    raise ValueError('Reconcile the previous training job before submitting another')
            finally:
                await conn.close()
            result.update(dry_run=True, model_id=metadata['id'], training_rows=prepared['training']['count'],
                          gold_rows=prepared['gold']['count'], bundle_sha256=prepared['sha256'])
        return result
    conn = await asyncpg.connect(os.environ['DATABASE_URL'])
    try:
        await conn.execute('SELECT pg_advisory_lock(871228)')
        try:
            await check_database_holdouts(conn, prepared, agent, region)
            if await conn.fetchval('SELECT EXISTS (SELECT 1 FROM tank.training_jobs WHERE tenant_id=$1 AND ledger_id IS NULL)', PLATFORM):
                raise ValueError('Reconcile the previous training job before submitting another')
            repo = f'{org}/tervory-own-zenas-za' if agent == 'zenas' else f'{org}/tervory-squad-{uuid.uuid4().hex}'
            if agent == 'tiger':
                repo = f'{org}/tervory-own-tiger-{uuid.uuid4().hex}'
            if prepared is not None:
                import tervor_registry
                repo = f"{org}/{metadata['id']}"
                if await conn.fetchval('SELECT 1 FROM tank.training_jobs WHERE tenant_id=$1 AND model_repo=$2', PLATFORM, repo):
                    raise ValueError('This model version already has a job; use a new version')
            # Recheck the current quote and all reservations under the submit lock. A
            # scheduler preview can be stale by the time the HF Jobs flavor is reserved.
            total_spent, today_spent = await spent(conn, PLATFORM)
            total_cap = Decimal(os.environ['HF_TRAIN_MAX_USD'])
            supplied = getattr(args, 'total_cap', None)
            if supplied is not None:
                if not supplied.is_finite() or supplied <= 0:
                    raise ValueError('Invalid cumulative training cap')
                total_cap = min(total_cap, supplied)
            if total_spent + amount > total_cap:
                raise ValueError('Cumulative training cost exceeds the explicit total cap')
            if os.environ.get(PER_RUN) and amount > money(PER_RUN):
                raise ValueError('Training quote exceeds ' + PER_RUN)
            if os.environ.get(PER_DAY) and today_spent + amount > money(PER_DAY):
                raise ValueError('Training quote exceeds ' + PER_DAY)
            if prepared is not None:
                await tervor_registry.register(conn, PLATFORM, metadata)
            pending = f'pending-{uuid.uuid4().hex}'
            # Autocommit the reservation before contacting HF. An uncertain submit
            # must remain blocking, even after an exception or process crash.
            await conn.execute('INSERT INTO tank.training_jobs(id,tenant_id,region,model_repo,estimated_usd) VALUES ($1,$2,$3,$4,$5)',
                               pending, PLATFORM, region, repo, amount)
            api.create_repo(repo_id=repo, private=True, repo_type='model')
            if api.model_info(repo).private is not True:
                raise ValueError('Output repository must be private')
            base_model, base_revision = configured_base(agent)
            config = {'base_model': base_model, 'base_revision': base_revision}
            if prepared is not None:
                import hashlib
                data = json.dumps(prepared, sort_keys=True, separators=(',', ':')).encode()
                config['bundle_sha256'] = hashlib.sha256(data).hexdigest()
                api.upload_file(repo_id=repo, path_in_repo='training-bundle.json', path_or_fileobj=data)
            api.upload_file(repo_id=repo, path_in_repo='training-config.json', path_or_fileobj=json.dumps(config).encode())
            job = api.run_uv_job(str(Path(__file__).with_name('train.py')), namespace=org,
                                flavor=flavor, timeout=args.minutes * 60,
                                env={'HF_HUB_OFFLINE': '0', 'TRANSFORMERS_OFFLINE': '0', 'HF_ORG': org, 'TRAIN_DAY': args.day, 'OUTPUT_REPO': repo,
                                     'TRAIN_AGENT': agent, 'TIGER_DATASET_REVISION': tiger_revision if agent == 'tiger' else ''},
                                secrets={'HF_TOKEN': os.environ['HF_TOKEN']})
            await conn.execute('UPDATE tank.training_jobs SET id=$1 WHERE id=$2 AND tenant_id=$3', job.id, pending, PLATFORM)
            await link_snapshot_batches(conn, job.id, repo, args.day, agent="tiger" if agent == "tiger" else "")
            print(f'Training job: {job.id}')
            return {'status': 'running', 'name': job.id, 'cost_usd': amount, 'hardware': flavor}
        finally:
            await conn.execute('SELECT pg_advisory_unlock(871228)')
    finally:
        await conn.close()



def cli(argv=None):
    # Imported launchers must cross the same fresh-process boundary as the
    # script entry point: Hugging Face caches its offline flag at import.
    if any(os.environ.get(name, '').upper() in {'1', 'ON', 'YES', 'TRUE'}
           for name in ('HF_HUB_OFFLINE', 'TRANSFORMERS_OFFLINE')):
        return online_cli(argv)
    parser = argparse.ArgumentParser()
    parser.add_argument('--minutes', type=int, default=120)
    parser.add_argument('--total-cap', type=Decimal, help='Optional cumulative platform training cap, including all prior bills')
    parser.add_argument('--hardware', help='HF Jobs flavor quoted before submission')
    parser.add_argument('--day', default='')
    parser.add_argument('--quote', action='store_true', help='Anonymous hardware quote only')
    parser.add_argument('--submit', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--agent', choices=['zenas', 'base', 'tiger', 'opli'], default='')
    parser.add_argument('--bundle', type=Path, help='Private tenant/product training and held-out gold bundle')
    parser.add_argument('--model-version', default='', help='Explicit Tervor version for a bundled run')
    parser.add_argument('--receipt', help='Local final HF billing receipt JSON; no credentials')
    parser.add_argument('--job-id', default='')
    parser.add_argument('--billed-usd', default='0')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    if args.quote:
        if not args.hardware or args.submit or args.receipt or args.job_id or args.bundle:
            parser.error('--quote requires --hardware and cannot be combined with a job operation')
        ensure_jobs_client()
        result = public_quote(args.hardware, args.minutes)
        print(json.dumps(result))
        return result
    if args.submit and args.dry_run:
        if args.agent == 'tiger':
            raise SystemExit('Training operation failed; dry-run cannot submit.')
        parser.error('Training operation failed: --submit and --dry-run are mutually exclusive')
    if args.submit:
        from datetime import date
        date.fromisoformat(args.day)
    try:
        result = asyncio.run(run(args))
        if args.json or result.get('status') == 'not_configured':
            print(json.dumps(result, default=str))
        elif result.get('status') == 'unconfigured':
            print(result['message'])
        return result
    except Exception:
        raise SystemExit('Training operation failed; check configuration, budget and provenance. Credentials are not logged.') from None


def online_cli(argv=None):
    """The standalone launch has the same narrow online boundary as Tank's route."""
    import subprocess
    import sys
    arguments = list(sys.argv[1:] if argv is None else argv)
    if any(os.environ.get(name, '').upper() in {'1', 'ON', 'YES', 'TRUE'}
           for name in ('HF_HUB_OFFLINE', 'TRANSFORMERS_OFFLINE')):
        child_env = dict(os.environ, HF_HUB_OFFLINE='0', TRANSFORMERS_OFFLINE='0')
        # A fresh process is essential: HF caches its offline flag at import.
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), *arguments],
                                env=child_env, check=False)
        if result.returncode:
            raise SystemExit(result.returncode)
        return None
    return cli(arguments)


if __name__ == '__main__':
    online_cli()
