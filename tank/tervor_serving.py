"""Opt-in bridge from private Tervor evidence to Tank's existing E7 ladder."""
import os

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal

import engine_quality
import tervor_base
from training_jobs import tervor_eval
import tervor_gpu
from training_jobs import tervor_neutrality
import tervor_registry


class Serving(BaseModel):
    """'vllm-lora': one adapter on the GPU server's approved base (tervor_gpu pins both)."""
    model_config = ConfigDict(extra='forbid')
    kind: Literal['hf-scale-zero', 'gguf', 'vllm-lora']
    artifact: str = Field(min_length=1, max_length=300, pattern=r'^[A-Za-z0-9][A-Za-z0-9._/-]*$')
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    revision: str | None = Field(default=None, pattern=r'^[a-f0-9]{40}$')
    base_sha256: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    min_replicas: Literal[0] = 0
    # Tervor Code: the pinned base the adapter loads on, served text-only (tervor_base).
    base: str | None = Field(default=None, max_length=200, pattern=r'^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$')
    base_revision: str | None = Field(default=None, pattern=r'^[a-f0-9]{40}$')
    text_only: bool | None = None

    @model_validator(mode='after')
    def pinned_base(self):
        gpu = self.kind == 'vllm-lora'
        if gpu != (self.revision is not None) or gpu != (self.base_sha256 is not None):
            raise ValueError('Only a vllm-lora adapter names a revision and its base digest, and it must')
        if gpu and self.base_sha256 == self.sha256:
            raise ValueError('An adapter cannot have the base checkpoint digest')
        return self

    def declared(self) -> dict:
        return self.model_dump(exclude_none=True)


def enabled():
    return os.environ.get('TERVOR_SERVING_ENABLED') == 'true'


async def pinned_candidates(rt, rows, *, tenant):
    """Shadow and graduation candidates: a trained one needs its pinned artifact and a
    passing neutrality report for that exact checkpoint (re-read on every selection)."""
    trained = [row for row in rows if row['model'].startswith('tervor-')]
    if not trained:
        return rows
    ordinary = [row for row in rows if not row['model'].startswith('tervor-')]
    if not enabled():
        return ordinary
    roster = {row['model_name']: row for row in await rt._roster_models()}
    def served(row):
        spec = roster.get(row['model'], {}).get('model_info', {}).get('tervor_serving', {})
        # A GPU adapter serves only while its own switch is on as well.
        return spec.get('sha256') == row['checkpoint'] and (spec.get('kind') != 'vllm-lora' or tervor_gpu.enabled())
    kept = []
    async with rt.pool().acquire() as conn:
        for row in trained:
            if served(row) and (await tervor_neutrality.passing(conn, tenant, row['model'], row['checkpoint'],
                                                               rt.box_region()))[0]:
                kept.append(row)
    return [*ordinary, *kept]


async def register(rt, body, *, by_user: str = 'founder'):
    if not enabled():
        raise HTTPException(409, 'Tervor serving is disabled; TERVOR_SERVING_ENABLED is unset')
    spec = body.serving
    if spec is None or spec.sha256 != body.checkpoint or '..' in spec.artifact.split('/'):
        raise HTTPException(422, 'A pinned scale-to-zero or GGUF serving artifact is required')
    if spec.kind == 'gguf' and not spec.artifact.endswith('.gguf'):
        raise HTTPException(422, 'Local artifacts must be GGUF')
    if spec.kind == 'vllm-lora':
        if not tervor_gpu.enabled():
            raise HTTPException(409, 'GPU serving is disabled; TERVOR_GPU_SERVING_ENABLED is unset')
        if not tervor_gpu.artifact_name(spec.artifact):
            raise HTTPException(422, 'GPU adapters are pinned ORG/NAME artifacts')
    if rt.is_build_only_model(body.model):
        raise HTTPException(422, 'Candidate must be on the serving roster')
    roster = {r['model_name']: r for r in await rt._roster_models()}
    declared = roster.get(body.model, {}).get('model_info', {}).get('tervor_serving')
    if declared != spec.declared():
        raise HTTPException(422, 'Serving artifact must match the existing LiteLLM roster')
    async with rt.pool().acquire() as conn:
        model = await tervor_registry.get(conn, body.tenant_id, body.model)
        if not model or not body.task_type.startswith(model['product'] + '.'):
            raise HTTPException(422, 'Model must belong to this tenant and product')
        if model['rung'] != ('local' if spec.kind == 'gguf' else 'own-trained'):
            raise HTTPException(422, 'Serving kind must match the registered rung')
        if spec.kind == 'vllm-lora':
            # The registry hands out the artifact: the roster spec must be this tenant's pin, on
            # the base the founder approved, or nothing is registered.
            pin = await tervor_gpu.pinned(conn, body.tenant_id, body.model)
            base = await tervor_gpu.base(conn)
            if (pin is None or base is None or pin['base_sha256'] != base['sha256']
                    or tervor_gpu.serving_spec(pin, base) != spec.declared()):
                raise HTTPException(422, 'GPU adapter must match its registry pin on the approved base')
        if model['version'].startswith('tervor-code-'):
            base = tervor_base.by_model(model['model_card'].get('base'))
            if (base is None or model['model_card'].get('base_revision') != base.revision
                    or not tervor_base.serving_matches(base, spec.declared())):
                raise HTTPException(422, 'Tervor Code serves only on its pinned base, text-only')
        try:
            await tervor_neutrality.require(conn, body.tenant_id, body.model, body.checkpoint, rt.box_region())
        except tervor_neutrality.Refused as error:
            raise HTTPException(422, str(error)) from None
        reports = await tervor_eval.reports(conn, body.tenant_id, body.model, region=rt.box_region())
        report = reports[0] if reports else {}
        current = await conn.fetchval('''SELECT model FROM tank.engine_state
            WHERE tenant_id=$1 AND region=$2 AND task_type=$3''', body.tenant_id, rt.box_region(), body.task_type)
        if current is None:
            current = (await rt.load_policy(body.task_type, body.tenant_id))['model']
        if (report.get('region') != rt.box_region() or report.get('eligible') is not True
                or report.get('status') != 'evaluated'
                or report.get('completed', 0) < 200 or report.get('quality_version') != engine_quality.VERSION
                or report.get('gold_sha256') not in model['data_hashes']
                or report.get('artifact_sha256') != body.checkpoint
                or report.get('baselines', {}).get(body.task_type) != current):
            raise HTTPException(422, 'Current pinned gold evaluation is required before shadowing')
        detail = dict(tenant_id=str(body.tenant_id), region=rt.box_region(), model_id=body.model,
            task_type=body.task_type, serving=spec.declared(), report_id=report['id'], rollback=current)
        async with conn.transaction():
            await conn.execute('''INSERT INTO tank.engine_candidates(tenant_id,region,task_type,model,checkpoint)
                VALUES($1,$2,$3,$4,$5) ON CONFLICT(tenant_id,region,task_type,model)
                DO UPDATE SET checkpoint=excluded.checkpoint,created_at=now()''',
                body.tenant_id, rt.box_region(), body.task_type, body.model, body.checkpoint)
            await conn.execute('''INSERT INTO tank.policy_log(task_type,action,by_user,detail)
                VALUES('tervor.serving','candidate',$2,$1::jsonb)''', tervor_registry.encoded(detail), by_user)
    return dict(state='candidate', model=body.model, checkpoint=body.checkpoint)


async def private_record(conn, tenant, model_id, *, region: str):
    model = await tervor_registry.get(conn, tenant, model_id)
    if model is None:
        return None
    reports = await tervor_eval.reports(conn, tenant, model_id, region=region)
    moves = await conn.fetch('''SELECT task_type,previous_model,samples,agreement FROM tank.engine_graduations
        WHERE tenant_id=$1 AND model=$2 AND region=$3 ORDER BY created_at DESC''', tenant, model_id, region)
    from training_jobs import tervor_bakeoff
    from training_jobs import tervor_continuous
    record = dict(manifest=model, promotion_reports=reports, graduations=[dict(row) for row in moves],
                  neutrality_reports=await tervor_neutrality.reports(conn, tenant, model_id, region=region),
                  decisions=await tervor_continuous.decisions(conn, tenant, region, model_id=model_id))
    if model['version'].startswith('tervor-code-'):
        record['base_bakeoff'] = tervor_bakeoff.summary()
    return record
