"""Workspace forwards model annotations through the authenticated Rig proxy."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from rig_three_d import build_router


class ModelInfoProxyTest(unittest.TestCase):
    def setUp(self):
        self.tenant = uuid4()
        self.payload = {
            "id": "display-model",
            "info_points": [{"position_mm": [10, 20, 30], "title": "Logo", "text": "Engraved"}],
        }
        self.body = {"tenant_id": str(self.tenant), "payload": self.payload}
        self.forward = AsyncMock(return_value=SimpleNamespace(status_code=200))
        self.scope = Mock(return_value=self.tenant)
        tank = SimpleNamespace(
            require_key=lambda: None,
            _rig_body=AsyncMock(return_value=self.body),
            _rig_tenant=self.scope,
            _rig_call=self.forward,
            _rig_response=Mock(return_value=JSONResponse({"saved": True})),
        )
        app = FastAPI()
        app.include_router(build_router(tank))
        self.client = TestClient(app)
        self.url = "/v1/rig/3d/workspace/set-info-points"

    def test_forward_model_points_with_workspace_actor_and_tenant(self):
        response = self.client.post(self.url, json=self.body, headers={"x-tervory-user": "admin"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.scope.assert_called_once()
        self.assertEqual(self.scope.call_args.args[1], self.body)
        self.forward.assert_awaited_once()
        method, path, params, raw = self.forward.await_args.args
        self.assertEqual((method, path, params), ("POST", "/v1/rig/internal/3d/workspace/set-info-points", []))
        self.assertEqual(json.loads(raw), {**self.body, "actor": "admin"})

    def test_actor_required_to_change_model_points(self):
        response = self.client.post(self.url, json=self.body)
        self.assertEqual(response.status_code, 403)
        self.forward.assert_not_awaited()
