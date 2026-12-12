from contextlib import redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import MagicMock, patch

import app as app_module


class ESP32GatewayTests(unittest.TestCase):
    def create_test_client(self):
        app = app_module.create_app()
        return app.test_client()

    def test_sensor_sample_is_saved_and_identifies_esp32(self):
        gateway = app_module.ESP32Gateway()
        sample_id = gateway.ingest_sensor_data(
            {
                "temperature": 28.5,
                "humidity": 62,
                "gas": 12,
                "fire_detected": False,
            },
            "192.168.1.45",
        )

        data, error = gateway.latest()
        status = gateway.status()
        self.assertEqual(sample_id, 1)
        self.assertEqual(data["temperature"], 28.5)
        self.assertIs(data["fire_detected"], False)
        self.assertIsNone(error)
        self.assertIs(status["connected"], True)
        self.assertEqual(status["device_ip"], "192.168.1.45")

    def test_sensor_sample_rejects_invalid_values(self):
        gateway = app_module.ESP32Gateway()

        with self.assertRaisesRegex(ValueError, "fire_detected"):
            gateway.ingest_sensor_data({"gas": 12}, "192.168.1.45")
        with self.assertRaisesRegex(ValueError, "finite number"):
            gateway.ingest_sensor_data(
                {"fire_detected": False, "gas": float("nan")},
                "192.168.1.45",
            )

    def test_sensor_sample_stays_fresh_for_the_status_timeout(self):
        gateway = app_module.ESP32Gateway()
        with patch.object(app_module.time, "time", return_value=100):
            gateway.ingest_sensor_data({"fire_detected": False}, "192.168.1.45")

        with patch.object(app_module.time, "time", return_value=104):
            data, error = gateway.latest()
            status = gateway.status()

        self.assertIsNotNone(data)
        self.assertIsNone(error)
        self.assertTrue(status["connected"])

        with patch.object(app_module.time, "time", return_value=106):
            data, error = gateway.latest()

        self.assertIsNone(data)
        self.assertEqual(error, "No fresh sensor data received")

    def test_device_command_is_forwarded_to_latest_esp32_ip(self):
        gateway = app_module.ESP32Gateway()
        gateway.ingest_sensor_data({"fire_detected": False}, "192.168.1.45")
        response = MagicMock()
        response.__enter__.return_value = response
        response.getcode.return_value = 200
        response.read.return_value = b'{"status":"ok"}'
        calls = []

        def fake_urlopen(req, timeout):
            calls.append((req, timeout))
            return response

        with patch.object(app_module.urllib.request, "urlopen", fake_urlopen):
            command = gateway.set_device_state("FAN_01", True, 60)

        self.assertEqual(
            command,
            {"device": "fan", "active": True, "power": 60},
        )
        request, timeout = calls[0]
        self.assertEqual(request.full_url, "http://192.168.1.45/control")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), command)
        self.assertEqual(timeout, 3)

    def test_fire_alarm_active_is_independent_from_raw_fire_detection(self):
        gateway = app_module.ESP32Gateway()
        gateway.ingest_sensor_data(
            {
                "fire_detected": False,
                "fire_alarm_silenced": False,
                "fire_alarm_active": True,
            },
            "192.168.1.45",
        )

        data, error = gateway.latest()

        self.assertIsNone(error)
        self.assertIs(data["fire_detected"], False)
        self.assertIs(data["fire_alarm_active"], True)

    def test_mosfet_relay_devices_are_mapped_to_esp32_relay_commands(self):
        gateway = app_module.ESP32Gateway()
        with patch.object(gateway, "_send_command") as send_command:
            fan_command = gateway.set_device_state("FAN_RELAY_01", True)
            heater_command = gateway.set_device_state("HEATER_RELAY_01", False, 0)

        self.assertEqual(
            fan_command,
            {"device": "fan_relay", "active": True, "power": 100},
        )
        self.assertEqual(
            heater_command,
            {"device": "heater_relay", "active": False, "power": 0},
        )
        self.assertEqual(send_command.call_count, 2)

    def test_unsupported_devices_are_rejected(self):
        gateway = app_module.ESP32Gateway()
        for device_id in ("MIST_01", "LIGHT_01", "FEEDER_01"):
            with self.subTest(device_id=device_id):
                with self.assertRaisesRegex(ValueError, "does not support device"):
                    gateway.set_device_state(device_id, True)

    def test_sensor_post_endpoint_accepts_esp32_sample(self):
        client = self.create_test_client()
        output = StringIO()
        with redirect_stdout(output):
            response = client.post(
                "/api/sensor",
                json={
                    "temperature": 28.5,
                    "humidity": 62,
                    "gas": 12,
                    "fire_detected": False,
                },
                environ_base={"REMOTE_ADDR": "192.168.1.45"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {"accepted": True, "sample_id": 1},
        )
        self.assertIn("temperature=28.5 C", output.getvalue())
        self.assertIn("humidity=62.0 %", output.getvalue())
        self.assertIn("gas=12.0", output.getvalue())
        self.assertIn("fire_alarm_active=0", output.getvalue())

    def test_sensor_endpoint_returns_current_data_when_sample_is_not_fresh(self):
        client = self.create_test_client()
        payload = {
            "temperature": 28.5,
            "humidity": 62,
            "gas": 12,
            "fire_detected": False,
        }
        with redirect_stdout(StringIO()):
            client.post("/api/sensor", json=payload)

        response = client.get("/api/sensor?after=1")

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["ready"], True)
        self.assertEqual(body["fresh"], False)
        self.assertEqual(body["sample_id"], 1)
        self.assertEqual(
            {key: body["data"][key] for key in payload},
            {
                "temperature": 28.5,
                "humidity": 62.0,
                "gas": 12.0,
                "fire_detected": False,
            },
        )
        self.assertEqual(body["data"]["sample_id"], 1)
        self.assertIsInstance(body["data"]["timestamp"], float)

if __name__ == "__main__":
    unittest.main()
