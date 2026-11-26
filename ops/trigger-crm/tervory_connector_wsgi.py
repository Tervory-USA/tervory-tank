"""Use the pinned BottleCRM app with a final organization-binding middleware."""
import os

from django.conf import settings
from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'crm.settings')
if 'tervory_exchange' not in settings.INSTALLED_APPS:
    settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, 'tervory_exchange']
_middleware = 'tervory_crm_middleware.OrganizationBinding'
if _middleware not in settings.MIDDLEWARE:
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, _middleware]
application = get_wsgi_application()

# Install one fixed-purpose view into this connector process. The pinned CRM's
# org, PAT scope middleware and DRF permissions authenticate the request first.
def install_customer_contacts():
    from importlib import import_module
    from uuid import UUID, uuid5

    from contacts.models import Contact
    from contacts.views import ContactsListView
    from django.db import IntegrityError, transaction
    from django.urls import clear_url_caches, path
    from rest_framework import serializers
    from rest_framework.response import Response
    from rest_framework.views import APIView


    class CustomerProfile(serializers.Serializer):
        user_id = serializers.RegexField(r"^customer:[A-Za-z0-9._-]+$", max_length=255)
        first_name = serializers.CharField(max_length=255, allow_blank=True)
        last_name = serializers.CharField(max_length=255, allow_blank=True)
        email = serializers.EmailField(required=False)


    class CustomerContact(APIView):
        permission_classes = ContactsListView.permission_classes

        def put(self, request):
            org = request.profile.org
            if not getattr(request, "_pat", None) or request.headers.get("X-Tervory-CRM-Organization") != str(org.pk):
                return Response(status=403)
            profile = CustomerProfile(data=request.data)
            profile.is_valid(raise_exception=True)
            fields = dict(profile.validated_data)
            user_id = fields.pop("user_id")
            # Equal emails never select a contact. Conflicting addresses fail closed.
            identity = uuid5(UUID(str(org.pk)), user_id)
            try:
                with transaction.atomic():
                    Contact.objects.update_or_create(org=org, pk=identity, source_ref=user_id, defaults=fields)
            except IntegrityError:
                return Response(status=409)
            return Response({"id": str(identity)})


    urls = import_module(settings.ROOT_URLCONF)
    urls.urlpatterns = [path("api/contacts/customer-signin/", CustomerContact.as_view()), *urls.urlpatterns]
    clear_url_caches()


if os.environ.get("TRIGGER_CUSTOMER_CRM_ENABLED") == "1":
    install_customer_contacts()
