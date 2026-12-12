import base64
import json
import logging
import os
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path


class EmailNotificationService:
    ADDRESS_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

    def __init__(self, notification_image_dir=None):
        self.logger = logging.getLogger(__name__)
        self.sent_notification_ids = set()
        self.sent_notification_lock = threading.Lock()
        self.notification_image_dir = Path(
            notification_image_dir
            or Path(__file__).resolve().parents[1] / "notification_images"
        )

    def configured(self):
        recipient = os.getenv("NOTIFICATION_EMAIL_TO", "").strip()
        if not self._valid_address(recipient):
            return False
        resend_key = os.getenv("RESEND_API_KEY", "").strip()
        resend_sender = self._email_from_value(
            os.getenv("RESEND_FROM_EMAIL", "").strip()
        )
        brevo_key = os.getenv("BREVO_API_KEY", "").strip()
        brevo_sender = os.getenv("BREVO_FROM_EMAIL", "").strip()
        return bool(
            (resend_key and self._valid_address(resend_sender))
            or (brevo_key and self._valid_address(brevo_sender))
        )

    def send(self, notification):
        notification_id = str(notification.get("id", ""))
        if not notification_id:
            raise ValueError("Notification ID is required")

        with self.sent_notification_lock:
            if notification_id in self.sent_notification_ids:
                self.logger.info(
                    "Skipping duplicate email for notification %s",
                    notification_id,
                )
                return False
            self.sent_notification_ids.add(notification_id)

        if not self.configured():
            self.logger.warning(
                "Email notification is not configured; BREVO_API_KEY, "
                "BREVO_FROM_EMAIL and NOTIFICATION_EMAIL_TO are required."
            )
            return False

        provider = self._provider()
        attachment = self._attachment(notification)
        message = self._message(notification, provider, attachment)
        endpoint = (
            "https://api.resend.com/emails"
            if provider == "resend"
            else "https://api.brevo.com/v3/smtp/email"
        )
        api_key = os.getenv(
            "RESEND_API_KEY" if provider == "resend" else "BREVO_API_KEY",
            "",
        ).strip()
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(message).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "ChickenCareAI/1.0",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(request, timeout=10):
                pass
        except urllib.error.HTTPError as error:
            self.logger.warning(
                "%s rejected notification email with status %s",
                provider,
                error.code,
            )
            return False
        except (urllib.error.URLError, TimeoutError) as error:
            self.logger.warning(
                "Could not reach %s for notification email: %s",
                provider,
                error,
            )
            return False
        return True

    def _provider(self):
        if os.getenv("RESEND_API_KEY", "").strip():
            return "resend"
        return "brevo"

    def _message(self, notification, provider=None, attachment=None):
        provider = provider or self._provider()
        title = str(notification.get("title") or "Thông báo mới")
        description = str(
            notification.get("description")
            or notification.get("subtitle")
            or "Bạn có thông báo mới."
        )
        timestamp = str(notification.get("timestamp") or "")
        recipient = os.getenv("NOTIFICATION_EMAIL_TO", "").strip()
        safe_title = self._escape(title)
        safe_description = self._escape(description)
        safe_timestamp = self._escape(timestamp)
        inline_image = ""
        if attachment:
            inline_image = (
                '<p style="margin:16px 0">'
                '<img src="cid:chickencare-detection" '
                'alt="Ảnh phát hiện AI" '
                'style="max-width:100%;height:auto;border-radius:8px">'
                "</p>"
            )
        if provider == "resend":
            sender = os.getenv("RESEND_FROM_EMAIL", "").strip()
            message = {
                "from": sender,
                "to": [recipient],
                "subject": title,
                "text": (
                    f"{title}\n\n{description}"
                    + (f"\n\nThời gian: {timestamp}" if timestamp else "")
                ),
                "html": (
                    "<h2>Smart Poultry AI</h2>"
                    f"<h3>{safe_title}</h3>"
                    f"<p>{safe_description}</p>"
                    f"{inline_image}"
                    + (
                        f'<p><small>Thời gian: {safe_timestamp}</small></p>'
                        if timestamp
                        else ""
                    )
                ),
            }
            if attachment:
                message["attachments"] = [{
                    "content": attachment["content"],
                    "filename": attachment["filename"],
                    "content_id": "chickencare-detection",
                }]
            return message

        sender_name = os.getenv("BREVO_FROM_NAME", "Smart Poultry AI").strip()
        sender_email = os.getenv("BREVO_FROM_EMAIL", "").strip()
        message = {
            "sender": {"name": sender_name, "email": sender_email},
            "to": [{"email": recipient}],
            "subject": title,
            "textContent": (
                f"{title}\n\n{description}"
                + (f"\n\nThời gian: {timestamp}" if timestamp else "")
            ),
            "htmlContent": (
                "<h2>Smart Poultry AI</h2>"
                f"<h3>{safe_title}</h3>"
                f"<p>{safe_description}</p>"
                f"{inline_image}"
                + (
                    f'<p><small>Thời gian: {safe_timestamp}</small></p>'
                    if timestamp
                    else ""
                )
            ),
        }
        if attachment:
            message["attachment"] = [{
                "content": attachment["content"],
                "name": attachment["filename"],
            }]
        return message

    def _attachment(self, notification):
        image_url = str(notification.get("imageUrl") or "")
        match = re.fullmatch(
            r"/api/notifications/images/([A-Za-z0-9_-]+)\.jpg",
            image_url,
        )
        if not match or match.group(1) != str(notification.get("id", "")):
            return None

        image_path = self.notification_image_dir / f"{match.group(1)}.jpg"
        try:
            image_bytes = image_path.read_bytes()
        except OSError as error:
            self.logger.warning(
                "Could not read AI notification image %s: %s",
                image_path,
                error,
            )
            return None

        if not image_bytes:
            return None
        return {
            "content": base64.b64encode(image_bytes).decode("ascii"),
            "filename": f"{match.group(1)}.jpg",
        }

    @classmethod
    def _valid_address(cls, value):
        return isinstance(value, str) and cls.ADDRESS_PATTERN.fullmatch(value) is not None

    @classmethod
    def _email_from_value(cls, value):
        match = re.search(r"<([^<>]+)>", value)
        return match.group(1).strip() if match else value

    @staticmethod
    def _escape(value):
        return (
            value.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&#39;")
        )
