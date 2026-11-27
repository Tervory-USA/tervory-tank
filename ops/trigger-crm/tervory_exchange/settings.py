"""Run the connector migration with the pinned CRM's database settings."""

from crm import settings as crm_settings

globals().update(
    {key: getattr(crm_settings, key) for key in dir(crm_settings) if key.isupper()}
)
INSTALLED_APPS = [*crm_settings.INSTALLED_APPS, "tervory_exchange"]
