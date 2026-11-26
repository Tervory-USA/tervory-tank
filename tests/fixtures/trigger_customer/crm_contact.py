"""Run against the pinned CRM runtime and an explicitly disposable loopback database."""
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

def main():
    root = Path(__file__).resolve().parents[3]
    if os.environ.get("DBHOST") != "127.0.0.1" or os.environ.get("DBNAME") != "customer_crm_test":
        raise SystemExit("Disposable customer CRM test database required")
    sys.path.insert(0, str(root / "ops/trigger-crm"))
    os.environ["TRIGGER_CUSTOMER_CRM_ENABLED"] = "1"
    from tervory_connector_wsgi import application
    from common.models import Org
    from contacts.models import Contact
    from django.db import transaction
    from django.test import RequestFactory
    from django.urls import resolve
    from rest_framework.test import force_authenticate

    assert callable(application)
    factory = RequestFactory()
    url = "/api/contacts/customer-signin/"
    view = resolve(url).func
    subject = "customer:42"


    def sync(org, family, expected=None):
        req = factory.put(url, {"user_id": subject, "first_name": "Test", "last_name": family},
                          content_type="application/json", HTTP_X_TERVORY_CRM_ORGANIZATION=str(expected or org.pk))
        req.org = org
        req.profile = SimpleNamespace(org=org, is_active=True)
        req._pat = object()
        force_authenticate(req, user=SimpleNamespace(is_authenticated=True))
        return view(req)


    with transaction.atomic():
        first, second = [Org.objects.create(name=str(uuid4())) for _ in range(2)]
        assert sync(first, "Initial").status_code == 200
        assert sync(first, "Updated").status_code == 200
        contact = Contact.objects.get(org=first, source_ref=subject)
        assert contact.last_name == "Updated"
        assert sync(first, "Refused", second.pk).status_code == 403
        assert not Contact.objects.filter(org=second, source_ref=subject).exists()
        assert sync(second, "Separate").status_code == 200
        assert Contact.objects.get(org=second, source_ref=subject).pk != contact.pk
        transaction.set_rollback(True)


if __name__ == "__main__":
    main()
