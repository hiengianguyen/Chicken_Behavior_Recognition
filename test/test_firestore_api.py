import importlib
from io import BytesIO
import json
import os
import unittest
import urllib.error
from unittest.mock import patch

from flask import Flask


firestore_api_module = importlib.import_module("src.firestore_api")


class FakeDocument:
    def __init__(self, records, collection_name, document_id):
        self.records = records
        self.collection_name = collection_name
        self.document_id = document_id

    def set(self, payload):
        self.records[(self.collection_name, self.document_id)] = payload


class FakeCollection:
    def __init__(self, records, collection_name):
        self.records = records
        self.collection_name = collection_name

    def document(self, document_id):
        return FakeDocument(self.records, self.collection_name, document_id)


class FakeFirestoreClient:
    def __init__(self):
        self.records = {}

    def collection(self, collection_name):
        return FakeCollection(self.records, collection_name)


class FakeEmailResponse:
    def __enter__(self):
        return self

    def __exit__(self, _exc_type, _exc_value, _traceback):
        return False


class FakeESP32:
    def __init__(self, error=None):
        self.error = error

    def set_device_state(self, device_id, enabled, power):
        if self.error:
            raise self.error
        return {"device": "fan", "active": enabled, "power": power}


class TestEmailNotificationTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(firestore_api_module.firestore_api)
        self.client = app.test_client()
        firestore_api_module._last_test_email_sent_at = None

    def test_test_email_requires_server_configuration(self):
        with patch.dict(os.environ, {
            "BREVO_API_KEY": "",
            "BREVO_FROM_EMAIL": "",
            "NOTIFICATION_EMAIL_TO": "",
        }):
            response = self.client.post("/api/notifications/test-email")

        self.assertEqual(response.status_code, 503)
        self.assertIn("BREVO_API_KEY", response.get_json()["error"])

    def test_test_email_sends_to_configured_recipient(self):
        env = {
            "BREVO_API_KEY": "test-key",
            "BREVO_FROM_EMAIL": "alerts@example.com",
            "BREVO_FROM_NAME": "Poultry AI",
            "NOTIFICATION_EMAIL_TO": "owner@example.com",
        }
        with patch.dict(os.environ, env), patch.object(
            firestore_api_module.urllib.request,
            "urlopen",
            return_value=FakeEmailResponse(),
        ) as urlopen:
            response = self.client.post("/api/notifications/test-email")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["sent"])
        self.assertIn("owner@example.com", response.get_json()["message"])
        outbound_request = urlopen.call_args.args[0]
        self.assertEqual(outbound_request.full_url, "https://api.brevo.com/v3/smtp/email")
        self.assertEqual(outbound_request.get_header("Api-key"), "test-key")
        payload = json.loads(outbound_request.data)
        self.assertEqual(payload["to"], [{"email": "owner@example.com"}])
        self.assertEqual(payload["sender"], {
            "name": "Poultry AI",
            "email": "alerts@example.com",
        })

    def test_test_email_returns_brevo_rejection_detail(self):
        env = {
            "BREVO_API_KEY": "test-key",
            "BREVO_FROM_EMAIL": "alerts@example.com",
            "NOTIFICATION_EMAIL_TO": "owner@example.com",
        }
        error = urllib.error.HTTPError(
            "https://api.brevo.com/v3/smtp/email",
            403,
            "Forbidden",
            {},
            BytesIO(b'{"message":"The sender has not been verified"}'),
        )
        with patch.dict(os.environ, env), patch.object(
            firestore_api_module.urllib.request,
            "urlopen",
            side_effect=error,
        ):
            response = self.client.post("/api/notifications/test-email")

        self.assertEqual(response.status_code, 502)
        self.assertIn("sender has not been verified", response.get_json()["error"])

    def test_test_email_explains_brevo_forbidden_response(self):
        env = {
            "BREVO_API_KEY": "test-key",
            "BREVO_FROM_EMAIL": "alerts@example.com",
            "NOTIFICATION_EMAIL_TO": "owner@example.com",
        }
        error = urllib.error.HTTPError(
            "https://api.brevo.com/v3/smtp/email",
            403,
            "Forbidden",
            {},
            BytesIO(b""),
        )
        with patch.dict(os.environ, env), patch.object(
            firestore_api_module.urllib.request,
            "urlopen",
            side_effect=error,
        ):
            response = self.client.post("/api/notifications/test-email")

        self.assertEqual(response.status_code, 502)
        self.assertIn("BREVO_API_KEY", response.get_json()["error"])


class DeviceUpsertTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(firestore_api_module.firestore_api)
        self.app = app
        self.client = app.test_client()
        self.firestore = FakeFirestoreClient()

    def save_device(self):
        return self.client.put(
            "/api/data/devices/FAN_01",
            json={
                "id": "FAN_01",
                "deviceId": "FAN_01",
                "enabled": True,
                "power": 60,
            },
        )

    def test_device_state_is_saved_when_esp32_is_not_configured(self):
        self.app.config["esp32_gateway"] = None
        with patch.object(firestore_api_module, "_get_client", return_value=self.firestore):
            response = self.save_device()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["saved"])
        self.assertFalse(response.get_json()["command_sent"])
        self.assertIn("not configured", response.get_json()["control_error"])
        self.assertEqual(
            self.firestore.records[("devices", "FAN_01")]["enabled"],
            True,
        )

    def test_device_state_is_saved_when_esp32_command_fails(self):
        self.app.config["esp32_gateway"] = FakeESP32(RuntimeError("ESP32 offline"))
        with patch.object(firestore_api_module, "_get_client", return_value=self.firestore):
            response = self.save_device()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["saved"])
        self.assertFalse(response.get_json()["command_sent"])
        self.assertEqual(response.get_json()["control_error"], "ESP32 offline")
        self.assertEqual(
            self.firestore.records[("devices", "FAN_01")]["enabled"],
            True,
        )

    def test_invalid_device_command_is_rejected_without_writing(self):
        self.app.config["esp32_gateway"] = FakeESP32(ValueError("invalid device"))
        with patch.object(firestore_api_module, "_get_client", return_value=self.firestore):
            response = self.save_device()

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.firestore.records, {})

    def test_successful_device_command_is_saved_and_confirmed(self):
        self.app.config["esp32_gateway"] = FakeESP32()
        with patch.object(firestore_api_module, "_get_client", return_value=self.firestore):
            response = self.save_device()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["saved"])
        self.assertTrue(response.get_json()["command_sent"])
        self.assertNotIn("control_error", response.get_json())
