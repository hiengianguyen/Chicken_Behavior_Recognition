import importlib
import unittest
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


class FakeESP32:
    def __init__(self, error=None):
        self.error = error

    def set_device_state(self, device_id, enabled, power):
        if self.error:
            raise self.error
        return {"device": "fan", "active": enabled, "power": power}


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
