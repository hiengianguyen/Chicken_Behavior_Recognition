"""Flask API for real-time chicken inference.

The API owns one background inference worker. The worker reads the configured
video source, runs ChickenPipeline, and stores the newest encoded frame and
status snapshot for the UI endpoints to consume.
"""

import argparse
import ipaddress
import json
import logging
import math
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import cv2
import paho.mqtt.client as mqtt
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, request
from flask_cors import CORS

from src.firestore_api import firestore_api
from src.pipeline.pipeline import ChickenPipeline

load_dotenv(Path(__file__).resolve().with_name(".env"), override=False)


class InferenceService:
    """Run one ChickenPipeline instance and expose its latest results safely."""

    def __init__(self, detector_model, behavior_model):
        self.detector_model = detector_model
        self.behavior_model = behavior_model
        self.pipeline = None
        self.capture = None
        self.worker = None
        self.stop_event = threading.Event()
        self.condition = threading.Condition()
        self.latest_frame = None
        self.latest_data = None
        self.frame_number = 0
        self.last_error = None
        self.source = None
        self.started_at = None

    def start(self, source=0):
        with self.condition:
            if self.worker and self.worker.is_alive():
                return False

            self.source = self._normalize_source(source)
            self.stop_event.clear()
            self.last_error = None
            self.frame_number = 0
            self.started_at = time.time()
            self.worker = threading.Thread(
                target=self._run,
                name="chicken-inference",
                daemon=True,
            )
            self.worker.start()
            return True

    def stop(self):
        self.stop_event.set()
        capture = self.capture
        if capture is not None:
            capture.release()

    def status(self):
        worker_running = bool(self.worker and self.worker.is_alive())
        with self.condition:
            data = self.latest_data
            return {
                "running": worker_running,
                "source": self.source,
                "frame_number": self.frame_number,
                "has_frame": self.latest_frame is not None,
                "last_error": self.last_error,
                "data_timestamp": data.get("timestamp") if data else None,
            }

    def latest(self):
        with self.condition:
            return self.latest_data

    def frame_stream(self):
        """Yield the newest JPEG as an MJPEG HTTP stream."""
        last_frame_number = -1
        while True:
            with self.condition:
                self.condition.wait_for(
                    lambda: self.frame_number != last_frame_number
                    or not (self.worker and self.worker.is_alive()),
                    timeout=2.0,
                )
                frame = self.latest_frame
                frame_number = self.frame_number
                running = bool(self.worker and self.worker.is_alive())

            if frame is not None and frame_number != last_frame_number:
                last_frame_number = frame_number
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    b"Cache-Control: no-cache\r\n\r\n" + frame + b"\r\n"
                )
            elif not running:
                break

    def _run(self):
        try:
            self.pipeline = ChickenPipeline(
                detector_model=self.detector_model,
                behavior_model=self.behavior_model,
            )
            self.capture = cv2.VideoCapture(self.source)
            if not self.capture.isOpened():
                raise RuntimeError(f"Cannot open video source: {self.source}")

            while not self.stop_event.is_set():
                ok, frame = self.capture.read()
                if not ok:
                    break

                processed_frame = self.pipeline.process(frame)
                ok, encoded = cv2.imencode(".jpg", processed_frame)
                if not ok:
                    continue

                with self.condition:
                    self.latest_frame = encoded.tobytes()
                    self.latest_data = self.pipeline.status_manager.snapshot()
                    self.frame_number += 1
                    self.condition.notify_all()
        except Exception as exc:
            with self.condition:
                self.last_error = str(exc)
                self.condition.notify_all()
        finally:
            if self.capture is not None:
                self.capture.release()
            self.capture = None
            with self.condition:
                self.condition.notify_all()

    @staticmethod
    def _normalize_source(source):
        if isinstance(source, int):
            return source
        source = str(source)
        return int(source) if source.isdigit() else source


class ESP32Gateway:
    """Receive sensor samples from an ESP32 and forward device commands over Wi-Fi."""

    def __init__(self, device_url=None):
        self.device_url = device_url.rstrip("/") if device_url else None
        self.condition = threading.Condition()
        self.latest_data = None
        self.device_ip = None
        self.sample_id = 0
        self.last_error = None

    def latest(self):
        with self.condition:
            if (
                self.latest_data is not None
                and time.time() - self.latest_data["timestamp"] > 3
            ):
                return None, self.last_error or "No fresh sensor data received"
            return self.latest_data, self.last_error

    def ingest_sensor_data(self, payload, device_ip):
        if not isinstance(payload, dict):
            raise ValueError("A JSON object is required")
        fire_detected = payload.get("fire_detected")
        if not isinstance(fire_detected, bool):
            raise ValueError("fire_detected must be a boolean")

        data = {"fire_detected": fire_detected}
        for key in ("fire_alarm_silenced", "fire_alarm_active"):
            if key in payload:
                if not isinstance(payload[key], bool):
                    raise ValueError(f"{key} must be a boolean")
                data[key] = payload[key]
        for key in ("temperature", "humidity", "gas"):
            if key not in payload:
                continue
            value = payload[key]
            if isinstance(value, bool):
                raise ValueError(f"{key} must be a finite number")
            try:
                value = float(value)
            except (TypeError, ValueError) as error:
                raise ValueError(f"{key} must be a finite number") from error
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number")
            data[key] = value

        normalized_ip = None
        if device_ip:
            try:
                normalized_ip = ipaddress.ip_address(device_ip).compressed
            except ValueError as error:
                raise ValueError("ESP32 source IP is invalid") from error

        with self.condition:
            self.sample_id += 1
            data["timestamp"] = time.time()
            data["sample_id"] = self.sample_id
            self.latest_data = data
            if normalized_ip:
                self.device_ip = normalized_ip
            self.last_error = None
            self.condition.notify_all()
            return self.sample_id

    def status(self):
        with self.condition:
            connected = bool(
                self.latest_data
                and time.time() - self.latest_data["timestamp"] <= 5
            )
            return {
                "transport": "wifi",
                "connected": connected,
                "has_sensor_data": self.latest_data is not None,
                "sample_id": self.sample_id,
                "device_ip": self.device_ip,
                "last_error": self.last_error
                or (None if connected else "No fresh sensor data received"),
            }

    def _control_url(self):
        if self.device_url:
            return f"{self.device_url}/control"
        with self.condition:
            device_ip = self.device_ip
            is_fresh = bool(
                self.latest_data
                and time.time() - self.latest_data["timestamp"] <= 10
            )
        if not device_ip or not is_fresh:
            raise RuntimeError("ESP32 has not sent a fresh Wi-Fi sensor sample")
        host = f"[{device_ip}]" if ":" in device_ip else device_ip
        return f"http://{host}/control"

    def _send_command(self, command):
        body = json.dumps(command).encode("utf-8")
        req = urllib.request.Request(
            self._control_url(),
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=3) as response:
                status_code = response.getcode()
                response_body = response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"ESP32 rejected the command (HTTP {error.code}): {detail}"
            ) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise RuntimeError(f"Could not reach ESP32 over Wi-Fi: {error}") from error

        if not 200 <= status_code < 300:
            raise RuntimeError(f"ESP32 returned HTTP {status_code}")
        try:
            result = json.loads(response_body)
        except json.JSONDecodeError as error:
            raise RuntimeError("ESP32 returned an invalid control response") from error
        if not isinstance(result, dict) or result.get("status") != "ok":
            raise RuntimeError("ESP32 did not confirm the command")

    def set_device_state(self, device_id, enabled, power=100):
        device_names = {
            "FAN_01": "fan",
            "WINDOW_01": "window",
            "HEATER_01": "heater",
            "MIST_01": "mist",
            "LIGHT_01": "light",
            "FEEDER_01": "feed",
        }
        if not isinstance(device_id, str):
            raise ValueError("deviceId must be a string")
        device = device_names.get(device_id)
        if device is None:
            raise ValueError(f"ESP32 does not support device: {device_id}")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        if isinstance(power, bool) or not isinstance(power, (int, float)):
            raise ValueError("power must be a number between 0 and 100")
        if not 0 <= power <= 100:
            raise ValueError("power must be a number between 0 and 100")

        command = {
            "device": device,
            "active": enabled,
            "power": int(power),
        }
        self._send_command(command)
        return command

    def silence_fire_alarm(self):
        command = {"device": "fire_alarm", "active": False, "power": 0}
        self._send_command(command)
        return command


class ERAMQTTPublisher:
    """Forward ESP32 sensor samples to an ERA IoT third-party MQTT device."""

    def __init__(self, auth_token, device_id, broker, port):
        self.topic_online = f"eoh/chip/{auth_token}/is_online"
        self.topic_data = f"eoh/chip/{auth_token}/third_party/{device_id}/data"
        self.client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=auth_token,
        )
        self.client.username_pw_set(username=auth_token, password=auth_token)
        self.client.will_set(
            self.topic_online,
            json.dumps({"ol": 0}),
            qos=1,
            retain=True,
        )
        self.client.on_connect = self._on_connect
        self.client.connect_async(broker, port, keepalive=60)
        self.client.loop_start()

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code != 0:
            logging.getLogger(__name__).error(
                "ERA MQTT connection failed: %s", reason_code
            )
            return

        logging.getLogger(__name__).info("Connected to ERA MQTT broker")
        result = client.publish(
            self.topic_online,
            json.dumps({"ol": 1}),
            qos=1,
            retain=True,
        )
        if result.rc != mqtt.MQTT_ERR_SUCCESS:
            logging.getLogger(__name__).error(
                "Could not publish ERA MQTT online status: %s", result.rc
            )

    def publish_sensor_data(self, data):
        payload = {
            key: data[key]
            for key in ("temperature", "humidity", "gas", "fire")
            if key in data
        }
        if "fire_detected" in data:
            payload["fire"] = int(data["fire_detected"])
        if not payload:
            raise ValueError("No supported sensor fields to publish to ERA")
        if not self.client.is_connected():
            raise RuntimeError("ERA MQTT client is not connected")

        result = self.client.publish(
            self.topic_data,
            json.dumps(payload),
            qos=1,
        )
        if result.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(
                f"ERA MQTT publish failed with result code {result.rc}"
            )
        result.wait_for_publish(timeout=3)
        if not result.is_published():
            raise RuntimeError("ERA MQTT publish was not acknowledged")
        return payload


def create_app():
    project_dir = Path(__file__).resolve().parent
    service = InferenceService(
        detector_model=str(project_dir / "models" / "best_obj.pt"),
        behavior_model=str(project_dir / "weights" / "best_model.pt"),
    )

    app = Flask(__name__)
    app.logger.setLevel(logging.INFO)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    CORS(app)
    app.register_blueprint(firestore_api)
    esp32 = ESP32Gateway(device_url=os.getenv("ESP32_URL"))
    era_mqtt_publisher = None
    era_mqtt_enabled = os.getenv("ERA_MQTT_ENABLED", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    if era_mqtt_enabled:
        era_auth_token = os.getenv("ERA_MQTT_AUTH_TOKEN")
        if not era_auth_token:
            raise RuntimeError(
                "ERA_MQTT_AUTH_TOKEN is required when ERA_MQTT_ENABLED is enabled"
            )
        era_mqtt_publisher = ERAMQTTPublisher(
            auth_token=era_auth_token,
            device_id=os.getenv("ERA_MQTT_DEVICE_ID", "cam_bien_1"),
            broker=os.getenv("ERA_MQTT_BROKER", "mqtt1.eoh.io"),
            port=int(os.getenv("ERA_MQTT_PORT", "1883")),
        )
    else:
        app.logger.info(
            "ERA MQTT forwarding is disabled; set ERA_MQTT_ENABLED=true and "
            "ERA_MQTT_AUTH_TOKEN to enable it."
        )
    app.config["esp32_gateway"] = esp32
    app.config["era_mqtt_publisher"] = era_mqtt_publisher
    app.config["inference_service"] = service

    @app.get("/api/sensor")
    def get_sensor():
        data, error = esp32.latest()
        if data is None:
            return jsonify({"ready": False, "data": None, "error": error}), 202

        try:
            after = int(request.args.get("after", "-1"))
        except ValueError:
            return jsonify({"error": "after must be an integer"}), 400

        if after >= data["sample_id"]:
            return jsonify({
                "ready": True,
                "fresh": False,
                "sample_id": data["sample_id"],
            })
        return jsonify({
            "ready": True,
            "fresh": True,
            "sample_id": data["sample_id"],
            "data": data,
        })

    @app.post("/api/sensor")
    @app.post("/api/sensors")
    def receive_sensor():
        payload = request.get_json(silent=True)
        try:
            sample_id = esp32.ingest_sensor_data(payload, request.remote_addr)
        except ValueError as error:
            return jsonify({"error": str(error)}), 400

        data, _ = esp32.latest()
        if data is not None:
            fire = int(data["fire_detected"]) if "fire_detected" in data else "N/A"
            print(
                "[SENSOR] "
                f"temperature={data.get('temperature', 'N/A')} C | "
                f"humidity={data.get('humidity', 'N/A')} % | "
                f"gas={data.get('gas', 'N/A')} | "
                f"fire={fire} | sample_id={sample_id}",
                flush=True,
            )

        publisher = app.config["era_mqtt_publisher"]
        if publisher:
            try:
                published_payload = publisher.publish_sensor_data(data or {})
            except (RuntimeError, ValueError) as error:
                app.logger.error("Could not forward sensor sample to ERA: %s", error)
                return jsonify({
                    "accepted": True,
                    "sample_id": sample_id,
                    "era_published": False,
                    "error": str(error),
                }), 502
            return jsonify({
                "accepted": True,
                "sample_id": sample_id,
                "era_published": True,
                "era_payload": published_payload,
            })
        return jsonify({"accepted": True, "sample_id": sample_id})

    @app.get("/api/video")
    def video():
        source = request.args.get("source", "0")
        if not service.worker or not service.worker.is_alive():
            service.start(source)
        return Response(
            service.frame_stream(),
            mimetype="multipart/x-mixed-replace; boundary=frame",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/latest-data")
    def latest_data():
        data = service.latest()
        if data is None:
            return jsonify({"ready": False, "data": None}), 202
        return jsonify({"ready": True, "data": data})

    @app.get("/api/status")
    def api_status():
        return jsonify(service.status())

    @app.get("/api/arduino/status")
    @app.get("/api/esp32/status")
    def esp32_status():
        state = esp32.status()
        return jsonify(state), (200 if state["connected"] else 503)

    @app.post("/api/fire-alarm/silence")
    def silence_fire_alarm():
        try:
            command = esp32.silence_fire_alarm()
        except RuntimeError as error:
            return jsonify({"error": str(error)}), 503
        return jsonify({"sent": True, "command": command})

    @app.post("/api/start")
    def start():
        payload = request.get_json(silent=True) or {}
        source = payload.get("source", request.args.get("source", "0"))
        started = service.start(source)
        return jsonify({"started": started, **service.status()}), 202

    @app.post("/api/stop")
    def stop():
        service.stop()
        return jsonify({"stopped": True, **service.status()})

    @app.get("/api/health")
    def health():
        return jsonify({"ok": True, **service.status()})

    return app


app = create_app()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="ChickenCareAI Flask API")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)
