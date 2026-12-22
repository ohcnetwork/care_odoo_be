import base64
import json
import logging

import requests
from rest_framework.exceptions import ValidationError

from care_odoo.settings import plugin_settings

logger = logging.getLogger(__name__)

# Odoo couldn't be reached, didn't answer in time, or the connection broke while its answer was read
CONNECTION_ERRORS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.ChunkedEncodingError,
    requests.exceptions.Timeout,
)


class OdooConnectionError(ValidationError):
    """The connection to Odoo failed rather than the request. Asking again may work."""


class OdooConnector:
    @classmethod
    def _request(cls, endpoint: str, data: dict, method: str, log_response: bool) -> requests.Response:
        # Include database name in credentials for Odoo session authentication
        auth = base64.b64encode(
            f"{plugin_settings.CARE_ODOO_USERNAME}:{plugin_settings.CARE_ODOO_PASSWORD}".encode()
        ).decode()

        url = f"{plugin_settings.CARE_ODOO_PROTOCOL}://{plugin_settings.CARE_ODOO_HOST}"
        if plugin_settings.CARE_ODOO_PORT:
            url += f":{plugin_settings.CARE_ODOO_PORT}"
        url += f"/{endpoint}"
        headers = {
            "Authorization": f"Basic {auth}",
            "Content-Type": "application/json",
            "db": plugin_settings.CARE_ODOO_DATABASE,
        }

        # Odoo's GET routes read only the query string. A body they leave unread on the socket can make the
        # server reset the connection, so GETs send none.
        body = None if method.upper() == "GET" else data

        # The Authorization header holds the Odoo password, so it is never logged
        logger.info("Odoo API request: %s %s %s", method, url, json.dumps(body, default=str) if body and log_response else "")
        response = requests.request(method, url, headers=headers, json=body, timeout=30)
        logger.info("Odoo API Response Status: %s", response.status_code)
        return response

    @classmethod
    def call_api(cls, endpoint: str, data: dict, method: str = "POST", log_response: bool = True) -> dict:
        """Call a custom Odoo addon API endpoint.

        Args:
            endpoint: The API endpoint path (e.g. 'api/create_invoice')
            data: The data to send in the request body
            log_response: False to leave out what is sent and answered: personal details, or too large to log

        Returns:
            dict: The JSON response from the API
        """
        return cls._call(endpoint, data, method, log_response, cls._json)

    @classmethod
    def download(cls, endpoint: str) -> bytes:
        """Get a file from an Odoo addon endpoint. Errors are raised as in call_api."""
        return cls._call(endpoint, {}, "GET", False, lambda response, log_response: response.content)

    @staticmethod
    def _json(response, log_response: bool) -> dict:
        response_json = response.json()
        if log_response:
            logger.info("Odoo API Response JSON: %s", response_json)
        return response_json

    @classmethod
    def _call(cls, endpoint: str, data: dict, method: str, log_response: bool, read):
        try:
            response = cls._request(endpoint, data, method, log_response)
            if not response.ok:
                error_msg = cls._json(response, log_response).get("message", str(response.reason))
                logger.error("Odoo API Response Error: %s", error_msg)
                raise ValidationError(str(error_msg))
            return read(response, log_response)
        except CONNECTION_ERRORS as e:
            logger.exception("Odoo API Connection Error: %s", str(e))
            raise OdooConnectionError(str(e)) from e
        except requests.exceptions.RequestException as e:
            logger.exception("Odoo API Resonse Processing Error: %s", str(e))
            raise ValidationError(str(e)) from e
