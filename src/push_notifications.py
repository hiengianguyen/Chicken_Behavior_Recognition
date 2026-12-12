import json
import logging
import os
import re
import threading
from pathlib import Path

from pywebpush import WebPushException, webpush


class PushSubscriptionStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()

    def subscribe(self, subscription):
        endpoint = subscription["endpoint"]
        with self.lock:
            subscriptions = self._read()
            subscriptions[endpoint] = subscription
            self._write(subscriptions)

    def unsubscribe(self, endpoint):
        with self.lock:
            subscriptions = self._read()
            subscriptions.pop(endpoint, None)
            self._write(subscriptions)

    def all(self):
        with self.lock:
            return list(self._read().values())

    def _read(self):
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError("Could not read push subscriptions.") from error
        if not isinstance(data, dict):
            raise RuntimeError("Push subscription storage is invalid.")
        return data

    def _write(self, subscriptions):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = self.path.with_suffix(".tmp")
            temporary_path.write_text(
                json.dumps(subscriptions, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            temporary_path.replace(self.path)
        except OSError as error:
            raise RuntimeError("Could not save push subscriptions.") from error


class PushNotificationService:
    def __init__(self, subscription_store):
        self.subscription_store = subscription_store
        self.logger = logging.getLogger(__name__)
        self.sent_notification_ids = set()
        self.sent_notification_lock = threading.Lock()

    def public_key(self):
        return os.getenv("VAPID_PUBLIC_KEY", "").strip()

    def is_configured(self):
        private_key = self.private_key()
        if not self.public_key() or not private_key:
            return False
        private_key_file = os.getenv("VAPID_PRIVATE_KEY_FILE", "").strip()
        return not private_key_file or Path(private_key).is_file()

    def private_key(self):
        private_key_file = os.getenv("VAPID_PRIVATE_KEY_FILE", "").strip()
        if private_key_file:
            path = Path(private_key_file)
            if not path.is_absolute():
                path = Path(__file__).resolve().parents[1] / path
            return str(path)
        return os.getenv("VAPID_PRIVATE_KEY", "").strip()

    def subject(self):
        subject = os.getenv("VAPID_SUBJECT", "mailto:admin@localhost").strip()
        if re.fullmatch(r"mailto:[^@\s]+@[^@\s]+\.[^@\s]+", subject):
            return subject
        self.logger.warning(
            "VAPID_SUBJECT is invalid; using the default mailto subject."
        )
        return "mailto:admin@localhost"

    def subscribe(self, subscription):
        self.subscription_store.subscribe(subscription)

    def unsubscribe(self, endpoint):
        self.subscription_store.unsubscribe(endpoint)

    def send(self, notification):
        if not self.is_configured():
            self.logger.warning(
                "Web Push is not configured; VAPID_PUBLIC_KEY and "
                "VAPID_PRIVATE_KEY are required."
            )
            return

        notification_id = str(notification.get("id", ""))
        if notification_id:
            with self.sent_notification_lock:
                if notification_id in self.sent_notification_ids:
                    self.logger.info(
                        "Skipping duplicate Web Push for notification %s",
                        notification_id,
                    )
                    return
                self.sent_notification_ids.add(notification_id)

        payload = json.dumps(
            {
                "title": notification.get("title", "Thông báo mới"),
                "body": notification.get("description")
                or notification.get("subtitle")
                or "Bạn có thông báo mới.",
                "tag": notification.get("id", "chickencare"),
                "url": "/?page=notifications",
                "category": notification.get("category", "system"),
            },
            ensure_ascii=False,
        )
        private_key = self.private_key()
        for subscription in self.subscription_store.all():
            try:
                webpush(
                    subscription_info=subscription,
                    data=payload,
                    vapid_private_key=private_key,
                    vapid_claims={"sub": self.subject()},
                )
            except WebPushException as error:
                status_code = getattr(error.response, "status_code", None)
                if status_code in {404, 410}:
                    self.subscription_store.unsubscribe(subscription["endpoint"])
                else:
                    self.logger.exception(
                        "Could not send Web Push notification",
                        exc_info=error,
                    )
            except Exception:
                self.logger.exception("Could not send Web Push notification")


def create_push_service():
    subscriptions_path = os.getenv(
        "PUSH_SUBSCRIPTIONS_FILE",
        str(Path(__file__).resolve().parents[1] / "push_subscriptions.json"),
    )
    return PushNotificationService(PushSubscriptionStore(subscriptions_path))
