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


class FakeBatch:
    def __init__(self, records):
        self.records = records
        self.pending = []

    def set(self, document, payload):
        self.pending.append((document, payload))

    def commit(self):
        for document, payload in self.pending:
            self.records[(document.collection_name, document.document_id)] = payload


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

    def batch(self):
        return FakeBatch(self.records)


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


class FakePushService:
    def __init__(self):
        self.subscription = None
        self.endpoint = None
        self.sent = []

    def is_configured(self):
        return True

    def public_key(self):
        return "public-key"

    def subscribe(self, subscription):
        self.subscription = subscription

    def unsubscribe(self, endpoint):
        self.endpoint = endpoint

    def send(self, notification):
        self.sent.append(notification)


class FakeEmailService:
    def __init__(self):
        self.sent = []

    def send(self, notification):
        self.sent.append(notification)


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


class PushSubscriptionTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(firestore_api_module.firestore_api)
        self.client = app.test_client()
        self.push_service = FakePushService()

    def test_vapid_public_key_is_returned(self):
        with patch.object(
            firestore_api_module,
            "push_service",
            self.push_service,
        ):
            response = self.client.get("/api/push/vapid-public-key")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["publicKey"], "public-key")

    def test_subscription_is_saved(self):
        subscription = {
            "endpoint": "https://push.example/subscription",
            "keys": {"p256dh": "key", "auth": "auth"},
        }
        with patch.object(
            firestore_api_module,
            "push_service",
            self.push_service,
        ):
            response = self.client.post(
                "/api/push/subscriptions",
                json=subscription,
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["saved"])
        self.assertEqual(self.push_service.subscription, subscription)

    def test_subscription_is_removed(self):
        endpoint = "https://push.example/subscription"
        with patch.object(
            firestore_api_module,
            "push_service",
            self.push_service,
        ):
            response = self.client.delete(
                "/api/push/subscriptions",
                json={"endpoint": endpoint},
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["removed"])
        self.assertEqual(self.push_service.endpoint, endpoint)


class NotificationUpsertTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(firestore_api_module.firestore_api)
        self.client = app.test_client()
        self.firestore = FakeFirestoreClient()
        self.push_service = FakePushService()
        self.email_service = FakeEmailService()

    def test_notification_upsert_sends_push(self):
        notification = {
            "title": "Cảnh báo gà tách đàn",
            "description": "Phát hiện 1 con gà tách đàn.",
            "category": "ai",
        }
        with (
            patch.object(
                firestore_api_module,
                "_get_client",
                return_value=self.firestore,
            ),
            patch.object(
                firestore_api_module,
                "push_service",
                self.push_service,
            ),
            patch.object(
                firestore_api_module,
                "email_service",
                self.email_service,
            ),
        ):
            response = self.client.put(
                "/api/data/notifications/AI-SEPARATION-123",
                json=notification,
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.firestore.records[
                ("notifications", "AI-SEPARATION-123")
            ]["title"],
            "Cảnh báo gà tách đàn",
        )
        self.assertEqual(len(self.push_service.sent), 1)
        self.assertEqual(len(self.email_service.sent), 1)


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


class SampleDataTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(firestore_api_module.firestore_api)
        self.client = app.test_client()
        self.firestore = FakeFirestoreClient()

    def test_device_sample_data_is_saved_without_esp32_command(self):
        with patch.object(firestore_api_module, "_get_client", return_value=self.firestore):
            response = self.client.post("/api/data/sample/devices")

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["saved"])
        self.assertEqual(len(body["items"]["devices"]), 5)
        self.assertEqual(len(self.firestore.records), 5)
        self.assertEqual(
            {record["id"] for record in body["items"]["devices"]},
            {"FAN_01", "HEATER_01", "WINDOW_01", "FAN_RELAY_01", "HEATER_RELAY_01"},
        )
        self.assertFalse(self.firestore.records[("devices", "FAN_01")]["enabled"])
        self.assertEqual(
            self.firestore.records[("devices", "FAN_01")]["controlSource"],
            "sample",
        )

    def test_power_sample_data_is_saved_with_history(self):
        with patch.object(firestore_api_module, "_get_client", return_value=self.firestore):
            response = self.client.post("/api/data/sample/power")

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["saved"])
        self.assertEqual(len(body["items"]["power"]), 5)
        self.assertEqual(len(body["items"]["historyPower"]), 7)
        self.assertEqual(len(self.firestore.records), 12)
        self.assertEqual(
            self.firestore.records[("power", "FAN_01")]["controlSource"],
            "sample",
        )
        self.assertEqual(
            len(self.firestore.records[("historyPower", next(
                record["id"] for record in body["items"]["historyPower"]
            ))]["devices"]),
            5,
        )

    def test_unknown_sample_collection_is_rejected(self):
        response = self.client.post("/api/data/sample/notifications")

        self.assertEqual(response.status_code, 404)
