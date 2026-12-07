"""Vouch command declarations: the same tools reach Command chat and the MCP endpoint (/mcp).

Tenant admins get the tools (developer keys keep the REST routes in tank/vouch.py); they are
left out of members' and the founder's catalogue so no one else's planning prompt grows.
Reads run at once. Every write (ask, receipt, cancel, decide, agent limits, freeze) is in
CONFIRMED: it waits for a person's Confirm in /chats, and the route refuses it without
that confirmed card. Off with the rest of Vouch unless VOUCH_ENABLED=true (routes answer 404).
"""
from vouch_args import AgentSetArgs, AskArgs, DecideArgs, FreezeArgs, ListAgents, ListPurchases, PurchaseArgs, ReceiptArgs

CLIENT = ['vouch.purchases', 'vouch.ask', 'vouch.receipt', 'vouch.cancel']
ADMIN = ['vouch.agents', 'vouch.agent.set', 'vouch.agent.freeze', 'vouch.decide']
TOOLS = {}
FOUNDER_TOOLS = []
TENANT_ADMIN_TOOLS = CLIENT + ADMIN
ADMIN_ONLY_TOOLS = frozenset()
REQUEST_BODY_TOOLS = frozenset(CLIENT + ADMIN)
CONFIRMED = frozenset(['vouch.ask', 'vouch.receipt', 'vouch.cancel', 'vouch.agent.set', 'vouch.agent.freeze', 'vouch.decide'])
PATH = '/v1/command/vouch/'


def adapters(command):
    A = command.Adapter
    return {
        'vouch.purchases': A('GET', PATH + 'purchases', ListPurchases, 'List Vouch purchases'),
        'vouch.ask': A('POST', PATH + 'ask', AskArgs, 'Ask Vouch before an agent buys'),
        'vouch.receipt': A('POST', PATH + 'receipt', ReceiptArgs, 'Record what was paid for an approved purchase'),
        'vouch.cancel': A('POST', PATH + 'cancel', PurchaseArgs, 'Cancel an approved purchase'),
        'vouch.agents': A('GET', PATH + 'agents', ListAgents, 'List agent budgets and vendor lists'),
        'vouch.agent.set': A('POST', PATH + 'agent', AgentSetArgs, "Set an agent's budget, line, level and vendors"),
        'vouch.agent.freeze': A('POST', PATH + 'freeze', FreezeArgs, 'Freeze or unfreeze an agent'),
        'vouch.decide': A('POST', PATH + 'decide', DecideArgs, 'Decide a held purchase'),
    }
