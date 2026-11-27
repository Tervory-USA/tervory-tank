"""Offline integration with a disposable Postgres database and a product write view."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import django
import pgserver
from django.conf import settings

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "ops/trigger-crm"))
server = pgserver.get_server(Path(sys.argv[1]), cleanup_mode="delete")
dsn = urlsplit(server.get_uri())
settings.configure(
    INSTALLED_APPS=["tervory_exchange"],
    DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
    DATABASES={
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": "postgres",
            "USER": dsn.username,
            "HOST": parse_qs(dsn.query).get("host", [dsn.hostname])[0],
            "PORT": dsn.port or "",
        }
    },
)
django.setup()

from django.core.management import call_command
from django.db import connection, models
from django.http import JsonResponse
from django.test import RequestFactory
from tervory_crm_middleware import OrganizationBinding
from tervory_exchange.models import ImportWrite
from tervory_exchange.requests import MODELS


class Account(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4)
    org_id = models.UUIDField()
    name = models.TextField()

    class Meta:
        app_label = "tervory_exchange"


call_command("migrate", interactive=False, verbosity=0)
with connection.schema_editor() as editor:
    editor.create_model(Account)
MODELS["accounts"] = "tervory_exchange.Account"
org, tenant, job, other_job = (uuid4() for _ in range(4))
with connection.cursor() as cursor:
    cursor.execute("CREATE ROLE crm_exchange_test")
    cursor.execute("GRANT USAGE ON SCHEMA public TO crm_exchange_test")
    cursor.execute(
        "GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO crm_exchange_test"
    )
    cursor.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO crm_exchange_test")
    cursor.execute("SET ROLE crm_exchange_test")
    cursor.execute("SELECT set_config('app.current_org', %s, false)", [str(org)])
calls = []


def view(request):
    calls.append(request.method)
    if request.method == "POST":
        obj = Account.objects.create(org_id=request.org.id, **json.loads(request.body))
    else:
        pk = UUID(request.path.strip("/").split("/")[-1])
        obj = Account.objects.get(pk=pk, org_id=request.org.id)
        if request.method == "PATCH":
            obj.name = json.loads(request.body)["name"]
            obj.save()
        else:
            obj.delete()
    return JsonResponse({"error": False, "id": str(obj.pk)})


def request(
    method, op, row, pk=None, body=None, run=job, current_tenant=tenant, expected=org
):
    path = "/api/accounts/" + (str(pk) + "/" if pk else "")
    req = RequestFactory().generic(
        method,
        path,
        data=json.dumps(body or {}),
        content_type="application/json",
        headers={
            "X-Tervory-CRM-Organization": str(expected),
            "X-Tervory-Import": str(run),
            "X-Tervory-Import-Row": str(row),
            "X-Tervory-Import-Tenant": str(current_tenant),
            "X-Tervory-Import-Action": op,
        },
    )
    req.org = SimpleNamespace(id=org)
    req._pat = object()
    return OrganizationBinding(view)(req)


body = {"name": "Offline company"}
r = request("POST", "apply", 1, body=body)
assert r.status_code == 200, r.content
pk = json.loads(r.content)["id"]
assert json.loads(request("POST", "apply", 1, body=body).content)["id"] == pk
assert request("POST", "apply", 1, run=other_job, body=body).status_code == 409
assert calls == ["POST"]
assert request("POST", "apply", 1, body={"name": "Changed"}).status_code == 409
assert request("DELETE", "undo", 1, pk, run=other_job).status_code == 409
assert request("DELETE", "undo", 1, pk, current_tenant=uuid4()).status_code == 409
assert request("DELETE", "undo", 1, pk, expected=uuid4()).status_code == 403
old = Account.objects.create(org_id=org, name="Original")
assert request("PATCH", "apply", 2, old.pk, {"name": "Updated"}).status_code == 200
assert request("DELETE", "undo", 2, old.pk).status_code == 409
assert request("DELETE", "undo", 1, old.pk).status_code == 409
assert (
    request("PATCH", "undo", 2, old.pk, {"name": "Client supplied"}).status_code == 200
)
old.refresh_from_db()
assert old.name == "Original"
assert request("DELETE", "undo", 1, pk).status_code == 200
assert request("DELETE", "undo", 1, pk).status_code == 200
assert list(Account.objects.values_list("pk", flat=True)) == [old.pk]
assert calls == ["POST", "PATCH", "PATCH", "DELETE"]
with connection.cursor() as cursor:
    cursor.execute(
        "SELECT set_config('tervory.import_tenant', %s, false)", [str(tenant)]
    )
    assert ImportWrite.objects.exists()
    cursor.execute(
        "SELECT set_config('tervory.import_tenant', %s, false)", [str(uuid4())]
    )
    assert not ImportWrite.objects.exists()
    cursor.execute(
        "SELECT set_config('tervory.import_tenant', %s, false)", [str(tenant)]
    )
    cursor.execute("SELECT set_config('app.current_org', %s, false)", [str(uuid4())])
    assert not ImportWrite.objects.exists()
connection.close()
