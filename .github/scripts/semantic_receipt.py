"""Read an actual client's published receipt and verify its ID with Tank."""
import json
import os
import sys
import urllib.request
from urllib.parse import urlsplit
from uuid import UUID

from engine_live_proof import fetch


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def verify(site, key):
    url = urlsplit(site)
    if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError('Expected a public HTTPS receipt URL')
    if not key:
        raise ValueError('Tank service key is unavailable')
    # The public client site gets no credentials. Never follow redirects with either request.
    with urllib.request.build_opener(NoRedirect).open(site, timeout=30) as response:
        raw = response.read(64 * 1024 + 1)
    if len(raw) > 64 * 1024:
        raise ValueError('Invalid receipt size')
    receipt = UUID(json.loads(raw)['ledger_id'])
    status, result = fetch(key)('GET', f'/v1/engine/live-proof/semantic-cache/{receipt}', None)
    if status != 200 or result['ledger_id'] != str(receipt) or result['cost_usd'] != 0:
        raise ValueError('No matching zero-cost calibrated receipt')
    return result


if __name__ == '__main__':
    try:
        result = verify(os.environ.get('ENGINE_SEMANTIC_LIVE_URL', ''), os.environ.get('TANK_API_KEY', ''))
        print(json.dumps(result, sort_keys=True))
    except (TypeError, KeyError, ValueError, OSError):
        sys.exit('Unable to verify a calibrated receipt from the configured client site')
