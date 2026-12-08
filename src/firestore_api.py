"""Firestore endpoints for UI-managed farm records."""

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import firebase_admin
from firebase_admin import credentials, firestore
from flask import Blueprint, current_app, jsonify, request


firestore_api = Blueprint("firestore_api", __name__)
COLLECTIONS = {"notifications", "devices", "automationRules", "power", "historyPower", "settings"}
_client = None
_client_lock = threading.Lock()
_email_send_lock = threading.Lock()
_last_test_email_sent_at = None
_EMAIL_ADDRESS_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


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
                os.getenv("FIREBASE_CREDENTIALS", "Database/key_2.json")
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


def _is_email_address(value):
    return isinstance(value, str) and _EMAIL_ADDRESS_PATTERN.fullmatch(value) is not None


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
            _get_client().collection("notifications").document(notification["id"]).set(
                _record_payload(notification)
            )
        except Exception as error:
            return _error_response(error)

    return jsonify({"triggered": True, "notification": notification})


