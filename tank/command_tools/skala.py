"""Skala tools share Command authorization, confirmation and durable receipts."""
import json
import re
from types import SimpleNamespace

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class TeachersArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')
    skill_id: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+$')


class RunArgs(TeachersArgs):
    input: dict
    version: str | None = Field(default=None, pattern=r'^\d+\.\d+\.\d+$')


class RollbackArgs(TeachersArgs):
    # No "confirmed" here: a plan cannot supply it. request_for adds it only
    # when the founder confirms the card.
    version: str = Field(pattern=r'^\d+\.\d+\.\d+$')
    review_token: str = Field(min_length=1, max_length=200)


class BrainDraftArgs(BaseModel):
    """Skala's brain (tank/skala_brain_routes.py): a new skill from a plain description."""
    model_config = ConfigDict(extra='forbid')
    request: str = Field(min_length=1, max_length=4000)


class BrainImproveArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')
    skill_md: str = Field(min_length=1, max_length=20000)
    request: str | None = Field(default=None, max_length=4000)


TOOLS = {}
FOUNDER_TOOLS = ['skala.list', 'skala.evals', 'skala.approve', 'skala.retire', 'ledger.receipts', 'ledger.savings', 'skala.teachers', 'skala.run', 'skala.rollback', 'skala.review', 'skala.brain.draft', 'skala.brain.improve']
# A workspace administrator may have Skala's brain draft a skill (paid, so confirmed). The draft is
# level L0 and is never installed by the brain.
TENANT_ADMIN_TOOLS = ['skala.brain.draft', 'skala.brain.improve']
ADMIN_ONLY_TOOLS = frozenset([])
REQUEST_BODY_TOOLS = frozenset(['skala.brain.draft', 'skala.brain.improve'])
CONFIRMED = frozenset(['skala.brain.draft', 'skala.brain.improve'])


def adapters(command):
    return {
        'skala.list': command.Adapter('GET', '/v1/skala', command.EmptyArgs, 'List skills'),
        'skala.evals': command.Adapter('POST', '/v1/skala/{skill_id}/{version}/evals', command.SkillVersionArgs, 'Run skill evaluations', True, 'paid_run'),
        'skala.approve': command.Adapter('POST', '/v1/skala/{skill_id}/{version}/approve', RollbackArgs, 'Approve a skill version', False, 'approve_skill'),
        'skala.retire': command.Adapter('POST', '/v1/skala/{skill_id}/{version}/retire', command.SkillVersionArgs, 'Retire a skill version', False, 'retire'),
        'ledger.receipts': command.Adapter('GET', '/v1/proof', command.ProofArgs, 'Read ledger receipts'),
        'ledger.savings': command.Adapter('GET', '/v1/proof', command.SavingsArgs, 'Read recorded costs and savings'),
        'skala.teachers': command.Adapter('GET', '/v1/training/teachers', TeachersArgs, 'skala.teachers'),
        'skala.review': command.Adapter('POST', '/v1/skala/{skill_id}/{version}/source-review', command.SkillVersionArgs, 'Review skill source'),
        'skala.run': command.Adapter('POST', '/v1/skala/{skill_id}/run', RunArgs, 'Run a skill', True, 'paid_run'),
        'skala.rollback': command.Adapter('POST', '/v1/skala/{skill_id}/{version}/rollback', RollbackArgs, 'Roll back a skill version', False, 'approve_skill'),
        'skala.brain.draft': command.Adapter('POST', '/v1/skala/brain/draft', BrainDraftArgs, 'Draft a skill', True),
        'skala.brain.improve': command.Adapter('POST', '/v1/skala/brain/improve', BrainImproveArgs, 'Improve a skill', True),
    }


def request_for(action, actor, adapter, region):
    args = dict(action.arguments)
    skill = args.pop('skill_id')
    if action.tool == 'skala.run':
        return 'POST', adapter.path.format(skill_id=skill), {}, {**args, 'tenant_id': str(actor.tenant_id), 'home_region': region, 'preview': False}
    version = args.pop('version')
    return 'POST', adapter.path.format(skill_id=skill, version=version), {}, {**args, 'by': actor.user_id, 'confirmed': True}


def parse(text, command):
    """Only explicit tool syntax; ambiguous natural language keeps the planner."""
    match = re.fullmatch(r'(skala\.[a-z]+|ledger\.(?:receipts|savings))(?:\s+([\s\S]+))?', text.strip())
    if not match or match[1] not in FOUNDER_TOOLS:
        return None
    name, tail = match[1], (match[2] or '').strip()
    try:
        if tail.startswith('{'):
            args = json.loads(tail)
        elif name == 'skala.teachers' and tail:
            args = {'skill_id': tail}
        elif name in {'skala.evals', 'skala.review', 'skala.retire'} and re.fullmatch(r'[A-Za-z0-9_.-]+@\d+\.\d+\.\d+', tail):
            skill, version = tail.rsplit('@', 1)
            args = {'skill_id': skill, 'version': version}
        elif not tail:
            args = {}
        else:
            raise ValueError
        adapter = command.ADAPTERS[name]
        valid = adapter.arguments.model_validate(args)
        return {'tool': name, 'arguments': valid.model_dump(exclude_none=True)}
    except (ValueError, TypeError, ValidationError):
        from fastapi import HTTPException
        raise HTTPException(422, "Invalid Skala command arguments.") from None


async def code_plan(actor, messages, task_id):
    if not messages or messages[-1].get('role') != 'user':
        return None
    import command
    action = parse(messages[-1].get('content', ''), command)
    if action is None:
        return None
    actor = await command.authorized_actor(actor)
    command.require_tool(actor, action['tool'])
    from trigger_routes import code_receipt
    receipt = await code_receipt(actor.tenant_id, 'command.turn', task_id=task_id, agent='tank')
    return SimpleNamespace(content=json.dumps({'text': '', 'actions': [action]}), ledger_id=receipt)


async def receipt_result(action, actor, result):
    import main
    import skala_savings
    value = dict(result) if isinstance(result, dict) else {'items': result}
    execution = value.get('receipt')
    if isinstance(execution, dict) and execution.get('tenant_id') == str(actor.tenant_id):
        return value
    if isinstance(execution, dict):
        if execution.get('tenant_id') != str(main.PLATFORM_TENANT):
            raise ValueError('Execution receipt belongs to another tenant')
        # Evaluation spend remains on the platform. The caller gets its own
        # zero-cost action receipt and the separately labelled execution proof.
        value['evaluation_receipt'] = execution
        value['paid_by_platform'] = True
    payload = {key: val for key, val in action.arguments.items() if key not in {'review_token', 'token'}}
    receipt = await skala_savings.record(main, tenant=actor.tenant_id,
        skill=action.tool + '@1', payload=payload,
        output={key: val for key, val in value.items() if key not in {'receipt', 'ledger_id', '_receipt', '_ledger_id', 'review_token', 'token'}})
    value.update(receipt=receipt, ledger_id=receipt['ledger_id'])
    return value
