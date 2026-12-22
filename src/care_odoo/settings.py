from typing import Any

import environ
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.signals import setting_changed
from django.dispatch import receiver
from rest_framework.settings import perform_import

from care_odoo.apps import PLUGIN_NAME

env = environ.Env()


class PluginSettings:  # pragma: no cover
    """
    A settings object that allows plugin settings to be accessed as
    properties. For example:

        from plugin.settings import plugin_settings
        print(plugin_settings.API_KEY)

    Any setting with string import paths will be automatically resolved
    and return the class, rather than the string literal.

    """

    def __init__(
        self,
        plugin_name: str = None,
        defaults: dict | None = None,
        import_strings: set | None = None,
        required_settings: set | None = None,
    ) -> None:
        if not plugin_name:
            raise ValueError("Plugin name must be provided")
        self.plugin_name = plugin_name
        self.defaults = defaults or {}
        self.import_strings = import_strings or set()
        self.required_settings = required_settings or set()
        self._cached_attrs = set()
        self.validate()

    def __getattr__(self, attr) -> Any:
        if attr not in self.defaults:
            raise AttributeError("Invalid setting: '%s'" % attr)

        # Try to find the setting from user settings, then from environment variables
        val = self.defaults[attr]
        try:
            val = self.user_settings[attr]
        except KeyError:
            try:
                val = env(attr, cast=type(val))
            except environ.ImproperlyConfigured:
                # Fall back to defaults
                pass

        # Coerce import strings into classes
        if attr in self.import_strings:
            val = perform_import(val, attr)

        self._cached_attrs.add(attr)
        setattr(self, attr, val)
        return val

    @property
    def user_settings(self) -> dict:
        if not hasattr(self, "_user_settings"):
            self._user_settings = getattr(settings, "PLUGIN_CONFIGS", {}).get(self.plugin_name, {})

        return self._user_settings

    def validate(self) -> None:
        """
        This method handles the validation of the plugin settings.
        It could be overridden to provide custom validation logic.

        the base implementation checks if all the required settings are truthy.
        """
        for setting in self.required_settings:
            if not getattr(self, setting):
                raise ImproperlyConfigured(
                    f'The "{setting}" setting is required. '
                    f'Please set the "{setting}" in the environment or the {PLUGIN_NAME} plugin config.'
                )

    def reload(self) -> None:
        """
        Deletes the cached attributes so they will be recomputed next time they are accessed.
        """
        for attr in self._cached_attrs:
            delattr(self, attr)
        self._cached_attrs.clear()
        if hasattr(self, "_user_settings"):
            delattr(self, "_user_settings")


# Default Odoo config variables
DEFAULTS = {
    "CARE_ODOO_HOST": "",
    "CARE_ODOO_PORT": "",
    "CARE_ODOO_PROTOCOL": "",
    "CARE_ODOO_DATABASE": "",
    "CARE_ODOO_USERNAME": "",
    "CARE_ODOO_PASSWORD": "",
    "CARE_PATIENT_OFFICIAL_IDENTIFIER": "",
    # Delay in seconds before running the cleanup verification task
    # This gives the transaction time to commit or rollback before checking
    "CARE_ODOO_CLEANUP_DELAY_SECONDS": 30,
    "CARE_INSURANCE_TAG_ID": "",
    "CARE_ODOO_INTERNAL_SUPPLIER_ID": "",
    # Maps a delivery order's destination location external ID to the Odoo GRN sequence code
    # used to number its vendor bill, e.g. "<location_id>=grn.lab.sequence,<location_id>=grn.number.sequence"
    "CARE_ODOO_GRN_SEQUENCE_MAP": {},
    # Store posted vendor bill costs on Care receipt lines every night at 2 am, for stock valuation
    "CARE_ODOO_VALUATION_COST_SYNC": False,
    # Keep an employee record in Odoo for every staff member, and send patients per department every night.
    # Needs the care_hr add-on (and care_hr_roster for the patient counts) in Odoo
    "CARE_ODOO_HR_SYNC": False,
}

# Required settings for production
REQUIRED_SETTINGS = {
    "CARE_ODOO_HOST",
    "CARE_ODOO_DATABASE",
    "CARE_ODOO_USERNAME",
    "CARE_ODOO_PASSWORD",
}


plugin_settings = PluginSettings(PLUGIN_NAME, defaults=DEFAULTS, required_settings=REQUIRED_SETTINGS)


@receiver(setting_changed)
def reload_plugin_settings(*args, **kwargs) -> None:
    setting = kwargs["setting"]
    if setting == "PLUGIN_CONFIGS":
        plugin_settings.reload()
