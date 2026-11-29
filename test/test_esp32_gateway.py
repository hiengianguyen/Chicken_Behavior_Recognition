from contextlib import redirect_stdout
from io import StringIO
import json
import os
import unittest
from unittest.mock import MagicMock, patch

with patch.dict(os.environ, {"ERA_MQTT_ENABLED": "false"}):
    import app as app_module


class ESP32GatewayTests(unittest.TestCase):
    def create_test_client(self):
        with patch.dict(os.environ, {"ERA_MQTT_ENABLED": "false"}):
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
        self.assertIs(response.get_json()["accepted"], True)
        self.assertIn("temperature=28.5 C", output.getvalue())
        self.assertIn("humidity=62.0 %", output.getvalue())
        self.assertIn("gas=12.0", output.getvalue())
        self.assertIn("fire=0", output.getvalue())

    def test_sensor_post_forwards_split_values_to_era(self):
        client = self.create_test_client()
        publisher = MagicMock()
        publisher.publish_sensor_data.return_value = {
            "temperature": 28.5,
            "humidity": 62.0,
            "fire": False,
        }
        client.application.config["era_mqtt_publisher"] = publisher

        response = client.post(
            "/api/sensor",
            json={
                "temperature": 28.5,
                "humidity": 62,
                "fire_detected": False,
            },
            environ_base={"REMOTE_ADDR": "192.168.1.45"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["era_published"])
        publisher.publish_sensor_data.assert_called_once()

    def test_era_mqtt_requires_auth_token_when_enabled(self):
        with patch.dict(
            os.environ,
            {"ERA_MQTT_ENABLED": "true"},
            clear=True,
        ):
            with self.assertRaisesRegex(RuntimeError, "ERA_MQTT_AUTH_TOKEN"):
                app_module.create_app()

    def test_era_publisher_sends_temperature_and_humidity_as_separate_fields(self):
        publisher = object.__new__(app_module.ERAMQTTPublisher)
        publisher.topic_data = "eoh/chip/token/third_party/cam_bien/data"
        publisher.client = MagicMock()
        publisher.client.is_connected.return_value = True
        publish_result = MagicMock()
        publish_result.rc = app_module.mqtt.MQTT_ERR_SUCCESS
        publish_result.is_published.return_value = True
        publisher.client.publish.return_value = publish_result

        payload = publisher.publish_sensor_data(
            {
                "temperature": 28.5,
                "humidity": 62,
                "fire_detected": False,
            }
        )

        self.assertEqual(
            payload,
            {"temperature": 28.5, "humidity": 62, "fire": 0},
        )
        self.assertIs(type(payload["fire"]), int)
        publisher.client.publish.assert_called_once_with(
            publisher.topic_data,
            json.dumps(payload),
            qos=1,
        )

    def test_era_publisher_encodes_detected_fire_as_one(self):
        publisher = object.__new__(app_module.ERAMQTTPublisher)
        publisher.topic_data = "eoh/chip/token/third_party/cam_bien/data"
        publisher.client = MagicMock()
        publisher.client.is_connected.return_value = True
        publish_result = MagicMock()
        publish_result.rc = app_module.mqtt.MQTT_ERR_SUCCESS
        publish_result.is_published.return_value = True
        publisher.client.publish.return_value = publish_result

        payload = publisher.publish_sensor_data({"fire_detected": True})

        self.assertEqual(payload["fire"], 1)
        self.assertIs(type(payload["fire"]), int)

    def test_era_publisher_reports_disconnected_client(self):
        publisher = object.__new__(app_module.ERAMQTTPublisher)
        publisher.client = MagicMock()
        publisher.client.is_connected.return_value = False

        with self.assertRaisesRegex(RuntimeError, "not connected"):
            publisher.publish_sensor_data({"temperature": 28.5})


if __name__ == "__main__":
    unittest.main()
