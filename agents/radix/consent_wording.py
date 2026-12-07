"""Wording for a client admin's written consent to Radix's active checks (founder, 7 Dec 2026:
the founder was never given options, so this is written to the copy standard and stands unless he
objects). The stored consent is this exact text for the domain, so the record shows what was agreed.
"""
from active_policy import BOUNDS

VERSION = '2026-12-07'


def wording(domain: str) -> dict:
    per_minute = BOUNDS['max_requests_per_minute']
    at_once = BOUNDS['max_concurrent']
    seconds = BOUNDS['max_duration_seconds']
    return {
        'version': VERSION,
        'title': f'Allow active checks on {domain}',
        'text': '\n'.join([
            f'I confirm that I own {domain}, or that its owner has given me written permission to have it tested.',
            f'Radix will send test requests to {domain} to look for security weaknesses.',
            'These requests can show up in your logs and set off your alerts.',
            f'Radix stays within set limits: {at_once} checks at a time, {per_minute} requests a minute, '
            f'and {seconds} seconds for each request.',
            f'Radix checks only {domain}.',
            f'You can withdraw this permission at any time, and active checks on {domain} stop.',
            'We keep a record of who gave this permission and when.',
        ]),
        'confirm': 'Allow active checks',
        'cancel': 'Cancel',
        'withdraw': 'Withdraw permission',
        'withdrawn': f'Active checks on {domain} are off.',
    }
