"""Firestore endpoints for UI-managed farm records."""

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import firebase_admin
from firebase_admin import credentials, firestore
from flask import Blueprint, current_app, jsonify, request

from src.email_notifications import EmailNotificationService
from src.push_notifications import create_push_service


firestore_api = Blueprint("firestore_api", __name__)
COLLECTIONS = {"notifications", "devices", "automationRules", "power", "historyPower", "settings"}
SAMPLE_DEVICES = [
    {"id": "FAN_01", "name": "Quạt hút thông gió", "category": "Thông gió"},
    {"id": "HEATER_01", "name": "Đèn sưởi hồng ngoại Khu A", "category": "Sưởi ấm"},
    {"id": "WINDOW_01", "name": "Mô-tơ cửa gió tự động", "category": "Cửa gió"},
    {"id": "FAN_RELAY_01", "name": "Nguồn MOSFET quạt", "category": "Nguồn MOSFET 12V"},
    {"id": "HEATER_RELAY_01", "name": "Nguồn MOSFET đèn sưởi", "category": "Nguồn MOSFET 12V"},
]
SAMPLE_POWER_DEVICES = [
    {"id": "FAN_01", "name": "Quạt hút thông gió", "wattage": 150, "hours": 5.5},
    {"id": "HEATER_01", "name": "Đèn sưởi hồng ngoại Khu A", "wattage": 1800, "hours": 4},
    {"id": "WINDOW_01", "name": "Mô-tơ cửa gió tự động", "wattage": 60, "hours": 6},
    {"id": "FAN_RELAY_01", "name": "Nguồn MOSFET quạt", "wattage": 0, "hours": 0},
    {"id": "HEATER_RELAY_01", "name": "Nguồn MOSFET đèn sưởi", "wattage": 0, "hours": 0},
]
SAMPLE_TARIFF_RATE = 2500
_client = None
_client_lock = threading.Lock()
_email_send_lock = threading.Lock()
_last_test_email_sent_at = None
_EMAIL_ADDRESS_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
push_service = create_push_service()
email_service = EmailNotificationService()


def _get_client():
    global _client
    if _client is not None:
        return _client

    with _client_lock:
        if _client is not None:
            return _client

        app = None
        try:
            app = firebase_admin.get_app()
        except ValueError:
            credentials_path = Path(
                os.getenv("FIREBASE_CREDENTIALS", "Database/key_3.json")
            )
            if not credentials_path.is_absolute():
                credentials_path = Path(__file__).resolve().parents[1] / credentials_path
            app = firebase_admin.initialize_app(
                credentials.Certificate(str(credentials_path))
            )

        _client = firestore.client(app=app)
        return _client


def _error_response(error):
    current_app.logger.exception("Firestore request failed", exc_info=error)
    return jsonify({"error": "Firestore is unavailable or the request is invalid."}), 503


def _valid_document_id(document_id):
    return bool(document_id) and len(document_id) <= 128 and "/" not in document_id


def _record_payload(payload):
    if not isinstance(payload, dict):
        return None
    record = dict(payload)
    record.pop("id", None)
    return record


def _sample_device_records(now):
    updated_at = now.isoformat()
    records = []
    for device in SAMPLE_DEVICES:
        record = {
            **device,
            "deviceId": device["id"],
            "enabled": False,
            "power": 0,
            "stateText": "Đang tắt · 0%",
            "controlSource": "sample",
            "updatedAt": updated_at,
        }
        if device["id"] == "WINDOW_01":
            record["positionPercent"] = 0
        records.append(record)
    return records


def _sample_power_records(now):
    usage_date = now.strftime("%Y-%m-%d")
    accounted_at = now.isoformat()
    records = []
    for device in SAMPLE_POWER_DEVICES:
        k_wh = device["wattage"] * device["hours"] / 1000
        records.append({
            **device,
            "deviceId": device["id"],
            "usageDate": usage_date,
            "tariffRate": SAMPLE_TARIFF_RATE,
            "kWh": k_wh,
            "cost": k_wh * SAMPLE_TARIFF_RATE,
            "accountedAt": accounted_at,
            "updatedAt": accounted_at,
            "controlSource": "sample",
        })
    return records


def _sample_history_records(now):
    factors = [0.82, 0.91, 1.03, 0.88, 1.12, 0.96, 1.08]
    records = []
    for offset, factor in zip(range(7, 0, -1), factors):
        date = now - timedelta(days=offset)
        date_key = date.strftime("%Y-%m-%d")
        devices = []
        for device in SAMPLE_POWER_DEVICES:
            hours = round(device["hours"] * factor, 2)
            k_wh = device["wattage"] * hours / 1000
            devices.append({
                "id": device["id"],
                "deviceId": device["id"],
                "name": device["name"],
                "wattage": device["wattage"],
                "hours": hours,
                "kWh": k_wh,
                "cost": k_wh * SAMPLE_TARIFF_RATE,
            })
        records.append({
            "id": date_key,
            "date": date_key,
            "tariffRate": SAMPLE_TARIFF_RATE,
            "devices": devices,
            "totalHours": sum(device["hours"] for device in devices),
            "totalKWh": sum(device["kWh"] for device in devices),
            "totalCost": sum(device["cost"] for device in devices),
            "savedAt": now.isoformat(),
        })
    return records


def _is_email_address(value):
    return isinstance(value, str) and _EMAIL_ADDRESS_PATTERN.fullmatch(value) is not None


def save_notification(notification):
    notification_id = notification.get("id")
    if not _valid_document_id(notification_id):
        raise ValueError("A valid notification ID is required")
    _get_client().collection("notifications").document(notification_id).set(
        _record_payload(notification)
    )
    try:
        push_service.send(notification)
    except Exception:
        logging.getLogger(__name__).exception("Could not send push notification")
    try:
        email_service.send(notification)
    except Exception:
        logging.getLogger(__name__).exception("Could not send email notification")


@firestore_api.get("/api/push/vapid-public-key")
def vapid_public_key():
    if not push_service.is_configured():
        return jsonify({
            "error": "Web Push chưa được cấu hình trên backend."
        }), 503
    return jsonify({"publicKey": push_service.public_key()})


@firestore_api.post("/api/push/subscriptions")
def save_push_subscription():
    payload = request.get_json(silent=True) or {}
    endpoint = payload.get("endpoint")
    keys = payload.get("keys")
    if (
        not isinstance(endpoint, str)
        or not endpoint.startswith("https://")
        or not isinstance(keys, dict)
        or not isinstance(keys.get("p256dh"), str)
        or not isinstance(keys.get("auth"), str)
    ):
        return jsonify({"error": "Push subscription không hợp lệ."}), 400

    try:
        push_service.subscribe({
            "endpoint": endpoint,
            "keys": {
                "p256dh": keys["p256dh"],
                "auth": keys["auth"],
            },
        })
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 503
    return jsonify({"saved": True})


@firestore_api.delete("/api/push/subscriptions")
def remove_push_subscription():
    payload = request.get_json(silent=True) or {}
    endpoint = payload.get("endpoint")
    if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
        return jsonify({"error": "Push subscription endpoint không hợp lệ."}), 400
    try:
        push_service.unsubscribe(endpoint)
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 503
    return jsonify({"removed": True})


@firestore_api.post("/api/notifications/test-email")
def send_test_email():
    global _last_test_email_sent_at

    api_key = os.getenv("BREVO_API_KEY", "").strip()
    sender_email = os.getenv("BREVO_FROM_EMAIL", "").strip()
    sender_name = os.getenv("BREVO_FROM_NAME", "Smart Poultry AI").strip()
    recipient = os.getenv("NOTIFICATION_EMAIL_TO", "").strip()
    if not api_key or not sender_email or not recipient:
        return jsonify({
            "error": (
                "Email chưa được cấu hình. Hãy đặt BREVO_API_KEY, BREVO_FROM_EMAIL "
                "và NOTIFICATION_EMAIL_TO trong .env của backend."
            )
        }), 503
    if not _is_email_address(sender_email) or not _is_email_address(recipient):
        return jsonify({"error": "Địa chỉ email người gửi hoặc người nhận trong cấu hình không hợp lệ."}), 503

    message = {
        "sender": {"name": sender_name, "email": sender_email},
        "to": [{"email": recipient}],
        "subject": "Thông báo thử - Smart Poultry AI",
        "textContent": (
            "Đây là email kiểm tra từ Smart Poultry AI.\n\n"
            "Cảnh báo môi trường chuồng nuôi: nhiệt độ đang ở mức 32°C. "
            "Vui lòng kiểm tra hệ thống quạt thông gió."
        ),
        "htmlContent": (
            "<h2>Thông báo thử - Smart Poultry AI</h2>"
            "<p>Cảnh báo môi trường chuồng nuôi: nhiệt độ đang ở mức "
            "<strong>32°C</strong>. Vui lòng kiểm tra hệ thống quạt thông gió.</p>"
            "<p>Đây là email kiểm tra do bạn yêu cầu từ Trung tâm Thông báo.</p>"
        ),
    }
    outbound_request = urllib.request.Request(
        "https://api.brevo.com/v3/smtp/email",
        data=json.dumps(message).encode("utf-8"),
        headers={
            "api-key": api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )

    with _email_send_lock:
        now = time.monotonic()
        remaining = 0 if _last_test_email_sent_at is None else 60 - (now - _last_test_email_sent_at)
        if remaining > 0:
            return jsonify({
                "error": f"Vui lòng chờ {int(remaining) + 1} giây trước khi gửi email thử tiếp theo."
            }), 429

        try:
            with urllib.request.urlopen(outbound_request, timeout=10):
                pass
        except urllib.error.HTTPError as error:
            current_app.logger.warning("Brevo rejected the test email with status %s", error.code)
            try:
                provider_error = json.loads(error.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                provider_error = {}

            provider_message = provider_error.get("message")
            if isinstance(provider_message, str) and provider_message.strip():
                error_message = f"Brevo từ chối email (HTTP {error.code}): {provider_message[:300]}"
            elif error.code in {401, 403}:
                error_message = (
                    "Brevo từ chối API key hoặc tài khoản. Kiểm tra BREVO_API_KEY, "
                    "trạng thái tài khoản và người gửi đã được xác minh trong Brevo."
                )
            else:
                error_message = f"Brevo từ chối email (HTTP {error.code}). Kiểm tra người gửi và nội dung yêu cầu."
            return jsonify({
                "error": error_message
            }), 502
        except (urllib.error.URLError, TimeoutError) as error:
            current_app.logger.warning("Could not reach Brevo to send test email: %s", error)
            return jsonify({"error": "Không kết nối được Brevo để gửi email."}), 502

        _last_test_email_sent_at = time.monotonic()

    return jsonify({"sent": True, "message": f"Đã gửi email thử đến {recipient} qua Brevo."})


@firestore_api.get("/api/data/<collection_name>")
def list_records(collection_name):
    if collection_name not in COLLECTIONS:
        return jsonify({"error": "Unknown collection."}), 404

    try:
        records = []
        for document in _get_client().collection(collection_name).limit(500).stream():
            records.append({"id": document.id, **(document.to_dict() or {})})
        return jsonify({"items": records})
    except Exception as error:
        return _error_response(error)


@firestore_api.put("/api/data/<collection_name>/<document_id>")
def upsert_record(collection_name, document_id):
    if collection_name not in COLLECTIONS:
        return jsonify({"error": "Unknown collection."}), 404
    payload = _record_payload(request.get_json(silent=True))
    if not _valid_document_id(document_id) or payload is None:
        return jsonify({"error": "A valid document ID and JSON object are required."}), 400

    command = None
    control_error = None
    if collection_name == "devices" and "enabled" in payload:
        device_id = payload.get("deviceId", document_id)
        esp32 = current_app.config.get("esp32_gateway")
        if esp32 is None:
            control_error = "ESP32 control is not configured."
        else:
            try:
                command = esp32.set_device_state(
                    device_id,
                    payload["enabled"],
                    payload.get("power", 100 if payload["enabled"] else 0),
                )
            except ValueError as error:
                return jsonify({"error": str(error)}), 400
            except RuntimeError as error:
                control_error = str(error)

    try:
        if collection_name == "notifications":
            save_notification({"id": document_id, **payload})
        else:
            _get_client().collection(collection_name).document(document_id).set(payload)
        response = {"id": document_id, "saved": True}
        if collection_name == "devices" and "enabled" in payload:
            response["command_sent"] = command is not None
            if control_error:
                response["control_error"] = control_error
        return jsonify(response)
    except Exception as error:
        return _error_response(error)


@firestore_api.delete("/api/data/<collection_name>/<document_id>")
def delete_record(collection_name, document_id):
    if collection_name not in COLLECTIONS:
        return jsonify({"error": "Unknown collection."}), 404
    if not _valid_document_id(document_id):
        return jsonify({"error": "A valid document ID is required."}), 400

    try:
        _get_client().collection(collection_name).document(document_id).delete()
        return jsonify({"id": document_id, "deleted": True})
    except Exception as error:
        return _error_response(error)


@firestore_api.post("/api/data/sample/<collection_name>")
def seed_sample_data(collection_name):
    if collection_name not in {"devices", "power"}:
        return jsonify({"error": "Unknown sample-data collection."}), 404

    try:
        now = datetime.now()
        client = _get_client()
        batch = client.batch()
        items = {}
        if collection_name == "devices":
            records = _sample_device_records(now)
            for record in records:
                batch.set(client.collection("devices").document(record["id"]), record)
            items["devices"] = records
        else:
            power_records = _sample_power_records(now)
            history_records = _sample_history_records(now)
            for record in power_records:
                batch.set(client.collection("power").document(record["id"]), record)
            for record in history_records:
                batch.set(client.collection("historyPower").document(record["id"]), record)
            items["power"] = power_records
            items["historyPower"] = history_records

        batch.commit()
        return jsonify({
            "saved": True,
            "collection": collection_name,
            "items": items,
        })
    except Exception as error:
        return _error_response(error)


@firestore_api.post("/api/notifications/classify")
def classify_notification():
    payload = request.get_json(silent=True) or {}
    sensor_type = payload.get("sensorType")
    operator = payload.get("operator")
    try:
        value = float(payload.get("value"))
        threshold = float(payload.get("threshold"))
    except (TypeError, ValueError):
        return jsonify({"error": "Numeric value and threshold are required."}), 400

    if sensor_type not in {"TEMP", "HUM", "NH3", "CO2"} or operator not in {">", ">=", "<", "<="}:
        return jsonify({"error": "Unsupported sensor type or comparison operator."}), 400

    units = {"TEMP": "°C", "HUM": "%", "NH3": "ppm", "CO2": "ppm"}
    labels = {"TEMP": "nhiệt độ", "HUM": "độ ẩm", "NH3": "nồng độ NH3", "CO2": "nồng độ CO2"}
    operator_labels = {">": "lớn hơn", ">=": "lớn hơn hoặc bằng", "<": "nhỏ hơn", "<=": "nhỏ hơn hoặc bằng"}
    triggered = {
        ">": value > threshold,
        ">=": value >= threshold,
        "<": value < threshold,
        "<=": value <= threshold,
    }[operator]
    if not triggered:
        return jsonify({"triggered": False, "notification": None})

    unit = units[sensor_type]
    label = labels[sensor_type]
    location = str(payload.get("location", "Chuồng nuôi"))[:120]
    severity = "critical" if sensor_type in {"NH3", "CO2"} or abs(value - threshold) >= 5 else "warning"
    notification = {
        "id": f"ENV-{int(time.time() * 1000)}",
        "category": "environment",
        "severity": severity,
        "sensorType": sensor_type,
        "operator": operator,
        "threshold": threshold,
        "sensorValue": f"{value:g} {unit}",
        "unit": unit,
        "sensorLabel": label,
        "title": f"Cảnh báo {label} {operator_labels[operator]} {threshold:g} {unit}",
        "subtitle": f"{label.capitalize()} hiện tại: {value:g} {unit} · {location}",
        "description": f"Giá trị {label} đo được là {value:g} {unit}, đã vượt điều kiện {operator} {threshold:g} {unit}.",
        "timestamp": time.strftime("%H:%M - %d/%m/%Y"),
        "read": False,
    }

    if payload.get("save", True):
        try:
            save_notification(notification)
        except Exception as error:
            return _error_response(error)

    return jsonify({"triggered": True, "notification": notification})


