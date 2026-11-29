"""Radix command declarations; argument classes remain exported by command."""
TOOLS = {'radix': ['radix.infra.scan', 'radix.active.consent', 'radix.active.consent.withdraw', 'radix.report', 'radix.deploy.override', 'radix.active.scan', 'radix.scan', 'radix.repo.scan', 'radix.repo.findings', 'radix.watch', 'radix.unwatch', 'radix.watches', 'radix.changes', 'radix.receipts', 'radix.answer', 'radix.verify_business', 'radix.entity_links', 'radix.account_links', 'radix.site_risk', 'radix.business_risk']}
FOUNDER_TOOLS = ['radix.domain.prove', 'radix.passive.scan', 'radix.findings']
TENANT_ADMIN_TOOLS = []
FOUNDER_ONLY_TOOLS = frozenset({'radix.deploy.override'})
ADMIN_ONLY_TOOLS = frozenset({'radix.infra.scan', 'radix.active.scan', 'radix.active.consent', 'radix.active.consent.withdraw'})
REQUEST_BODY_TOOLS = frozenset([])
CONFIRMED = frozenset(['radix.answer', 'radix.verify_business', 'radix.entity_links', 'radix.account_links', 'radix.site_risk', 'radix.business_risk', 'radix.active.consent', 'radix.active.consent.withdraw', 'radix.active.scan', 'radix.deploy.override', 'radix.infra.scan', 'radix.repo.scan'])

from pydantic import BaseModel, ConfigDict, Field
from uuid import UUID

class BusinessArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')
    evidence: dict

class AnswerArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str = Field(min_length=1, max_length=4000)
    reference_id: UUID | None = None

def adapters(command):
    return {
        'radix.report': command.Adapter('GET', '/v1/command/radix/reports', command.RadixFindingsArgs, 'radix.findings'),
        'radix.deploy.override': command.Adapter('POST', '/v1/command/radix/deploy/override', command.RadixDeployOverrideArgs, 'radix.changes'),
        'radix.active.consent': command.Adapter('POST', '/v1/radix/passive/consent', command.RadixConsentArgs, 'radix.watch'),
        'radix.active.consent.withdraw': command.Adapter('POST', '/v1/radix/passive/consent-withdraw', command.RadixDomainArgs, 'radix.unwatch'),
        'radix.infra.scan': command.Adapter('POST', '/v1/radix/passive/infra', command.RadixActiveArgs, 'radix.passive.scan'),
        'radix.active.scan': command.Adapter('POST', '/v1/radix/passive/active', command.RadixActiveArgs, 'radix.passive.scan'),
        'radix.watch': command.Adapter('POST', '/v1/radix/passive/watch', command.RadixWatchArgs, 'radix.watch'),
        'radix.unwatch': command.Adapter('POST', '/v1/radix/passive/unwatch', command.RadixDomainArgs, 'radix.unwatch'),
        'radix.watches': command.Adapter('GET', '/v1/radix/passive/watches', command.EmptyArgs, 'radix.watches'),
        'radix.changes': command.Adapter('GET', '/v1/radix/passive/changes', command.RadixDomainArgs, 'radix.changes'),
        'radix.domain.prove': command.Adapter('POST', '/v1/radix/passive/domains', command.RadixDomainArgs, 'radix.domain.prove'),
        'radix.passive.scan': command.Adapter('POST', '/v1/radix/passive/scans', command.RadixPassiveArgs, 'radix.passive.scan'),
        'radix.findings': command.Adapter('GET', '/v1/radix/passive/scans/{scan_id}/findings', command.RadixFindingsArgs, 'radix.findings'),
        'radix.repo.scan': command.Adapter('POST', '/v1/command/radix/repo/scan', command.RadixRepoArgs, 'radix.repo.scan'),
        'radix.repo.findings': command.Adapter('GET', '/v1/command/radix/repo/findings', command.RadixFindingsArgs, 'radix.repo.findings'),
        'radix.scan': command.Adapter('POST', '/v1/skala/scan.static/run', command.ScanArgs, 'Scan supplied source text', False, 'other', 'scan.static'),
        'radix.receipts': command.Adapter('GET', '/v1/command/radix/receipts', command.EmptyArgs, 'Receipts'),
        'radix.answer': command.Adapter('POST', '/v1/command/radix/answer', AnswerArgs, 'Radix'),
        'radix.verify_business': command.Adapter('POST', '/v1/command/radix/business/verify_business', BusinessArgs, 'radix.verify_business'),
        'radix.entity_links': command.Adapter('POST', '/v1/command/radix/business/entity_links', BusinessArgs, 'radix.entity_links'),
        'radix.account_links': command.Adapter('POST', '/v1/command/radix/business/account_links', BusinessArgs, 'radix.account_links'),
        'radix.site_risk': command.Adapter('POST', '/v1/command/radix/business/site_risk', BusinessArgs, 'radix.site_risk'),
        'radix.business_risk': command.Adapter('POST', '/v1/command/radix/business/business_risk', BusinessArgs, 'radix.business_risk'),
    }


async def code_plan(actor, messages, task_id):
    # Explicit JSON command arguments are parsed by code on every client.
    import json
    import command
    if not messages or messages[-1].get('role') != 'user':
        return None
    tool, _, raw = messages[-1].get('content', '').strip().partition(' ')
    if tool not in TOOLS['radix'] and tool not in FOUNDER_TOOLS:
        return None
    if raw.strip() and not raw.lstrip().startswith('{'):
        return None
    actor = await command.authorized_actor(actor)
    command.require_tool(actor, tool)
    try:
        args = json.loads(raw) if raw.strip() else {}
    except ValueError:
        from fastapi import HTTPException
        raise HTTPException(422, 'The action arguments are invalid') from None
    action = command.validate_action(command.PlannedAction(tool=tool, arguments=args), actor)
    from main import RouteRequest, _record_local
    return await _record_local(RouteRequest(tenant_id=actor.tenant_id, agent='radix',
        task_type='command.turn', messages=messages), {}, model='code', rung=3,
        content=json.dumps({'text':'', 'actions':[action.model_dump(mode='json')]}), task_id=task_id)
