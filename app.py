"""Flask API for real-time chicken inference.

The API owns one background inference worker. The worker reads the configured
video source, runs ChickenPipeline, and stores the newest encoded frame and
status snapshot for the UI endpoints to consume.
"""

import argparse
from html import escape as escape_html
import ipaddress
import json
import logging
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import cv2
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, request, send_from_directory, url_for
from flask_cors import CORS

from src.behavior.notification_manager import BehaviorNotificationManager
from src.firestore_api import firestore_api, save_notification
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
        self.notification_image_dir = (
            Path(__file__).resolve().parent / "notification_images"
        )
        self.behavior_notifications = BehaviorNotificationManager(
            self._save_behavior_notification
        )

    def _save_behavior_notification(self, notification, image_bytes):
        image_url = None
        if image_bytes:
            self.notification_image_dir.mkdir(parents=True, exist_ok=True)
            image_path = self.notification_image_dir / f"{notification['id']}.jpg"
            image_path.write_bytes(image_bytes)
            image_url = f"/api/notifications/images/{notification['id']}.jpg"

        if image_url:
            notification["imageUrl"] = image_url
        save_notification(notification)

    def start(self, source=0):
        with self.condition:
            if self.worker and self.worker.is_alive():
                return False

            self.source = self._normalize_source(source)
            self.stop_event.clear()
            self.last_error = None
            self.frame_number = 0
            self.started_at = time.time()
            self.behavior_notifications.reset()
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

            if isinstance(self.source, int):
                self.capture.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                self.capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
                width = int(self.capture.get(cv2.CAP_PROP_FRAME_WIDTH))
                height = int(self.capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
                logging.getLogger(__name__).info(
                    "Webcam resolution: %sx%s", width, height
                )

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

                try:
                    self.behavior_notifications.update(
                        self.latest_data,
                        encoded.tobytes(),
                    )
                except Exception:
                    logging.getLogger(__name__).exception(
                        "Could not save AI behavior notification"
                    )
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

    SENSOR_FRESHNESS_SECONDS = 5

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
                and time.time() - self.latest_data["timestamp"]
                > self.SENSOR_FRESHNESS_SECONDS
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
        data.setdefault("fire_alarm_active", fire_detected)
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
                and time.time() - self.latest_data["timestamp"]
                <= self.SENSOR_FRESHNESS_SECONDS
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
            "FAN_RELAY_01": "fan_relay",
            "WINDOW_01": "window",
            "HEATER_01": "heater",
            "HEATER_RELAY_01": "heater_relay",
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
    app.config["esp32_gateway"] = esp32
    app.config["inference_service"] = service

    @app.get("/api/notifications/images/<notification_id>.jpg")
    def notification_image(notification_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", notification_id):
            return jsonify({"error": "Invalid notification image ID."}), 404
        return send_from_directory(
            service.notification_image_dir,
            f"{notification_id}.jpg",
            mimetype="image/jpeg",
        )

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
                "data": data,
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
            fire_alarm_active = data.get("fire_alarm_active", "N/A")
            print(
                "[SENSOR] "
                f"temperature={data.get('temperature', 'N/A')} C | "
                f"humidity={data.get('humidity', 'N/A')} % | "
                f"gas={data.get('gas', 'N/A')} | "
                f"fire_alarm_active={int(fire_alarm_active)} "
                f"| sample_id={sample_id}",
                flush=True,
            )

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

    @app.get("/stream")
    def stream_page():
        source = request.args.get("source", "0")
        stream_url = escape_html(url_for("video", source=source), quote=True)
        return Response(
            "<!doctype html>"
            '<html lang="vi"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            "<title>Chicken stream</title>"
            "<style>"
            "html,body{width:100%;height:100%;margin:0;background:#000;overflow:hidden}"
            "body{display:grid;place-items:center}"
            "img{display:block;width:min(100vw,177.78vh);height:min(100vh,56.25vw);"
            "aspect-ratio:16/9;object-fit:contain}"
            "</style></head><body>"
            f'<img src="{stream_url}" alt="Chicken video stream">'
            "</body></html>",
            mimetype="text/html",
            headers={"Cache-Control": "no-cache"},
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
