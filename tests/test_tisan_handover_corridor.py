"""Tank's founder-only corridor to Tisan's go-live handover routes."""
import ast
import os
import types
from pathlib import Path

import httpx
import pytest
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import Response


def corridor(monkeypatch, upstream):
    source = Path(__file__).resolve().parents[1] / 'tank/main.py'
    nodes = [n for n in ast.parse(source.read_text()).body if getattr(n, 'name', '') == 'tisan_handover_proxy']
    assert len(nodes) == 1

    async def require_admin(x_tank_key: str = Header(default=''), x_tervory_admin: str = Header(default='')):
        if x_tank_key != 'workspace-test-only' or x_tervory_admin != 'founder':
            raise HTTPException(404, 'not found')
    import sys
    monkeypatch.setitem(sys.modules, 'admin', types.SimpleNamespace(require_admin=require_admin))
    ns = dict(app=FastAPI(), Depends=Depends, Request=Request, Response=Response, HTTPException=HTTPException,
              os=os, httpx=httpx, _http=httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'), ns)
    return ns['app']


@pytest.mark.asyncio
async def test_only_founder_and_fixed_routes_reach_tisan(monkeypatch):
    monkeypatch.setenv('TANK_KEY_TISAN', 'room-test-only')
    seen = []

    def upstream(request):
        seen.append((request.method, request.url.path, dict(request.url.params), request.headers['x-tank-key'],
                     request.headers['x-tervory-admin']))
        if request.url.path == '/handover/download':
            return httpx.Response(200, content=b'gz', headers={'content-disposition': 'attachment; filename="site-build-1.tar.gz"'})
        return httpx.Response(200, json={'ok': True})

    app = corridor(monkeypatch, upstream)
    founder = {'x-tank-key': 'workspace-test-only', 'x-tervory-admin': 'founder'}
    query = {'tenant_id': '11111111-1111-1111-1111-111111111111', 'slug': 'site', 'build': '1'}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://tank') as tank:
        assert (await tank.post('/v1/tisan/handover/create', json={})).status_code == 404
        assert (await tank.get('/v1/tisan/handover/download', params=query,
                               headers={**founder, 'x-tervory-admin': 'member'})).status_code == 404
        assert (await tank.post('/v1/tisan/handover/download', headers=founder)).status_code == 404
        assert (await tank.get('/v1/tisan/handover/anything', headers=founder)).status_code == 404
        assert not seen
        assert (await tank.post('/v1/tisan/handover/create', json=query, headers=founder)).status_code == 200
        download = await tank.get('/v1/tisan/handover/download', params=query, headers=founder)
        assert download.content == b'gz' and download.headers['content-type'] == 'application/gzip'
        assert 'site-build-1.tar.gz' in download.headers['content-disposition']
    assert [(m, p) for m, p, *_ in seen] == [('POST', '/handover'), ('GET', '/handover/download')]
    assert seen[1][2] == query and all(row[3] == 'room-test-only' and row[4] == 'founder' for row in seen)
