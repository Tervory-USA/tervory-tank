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
