import json
import os
import tempfile
import unittest
from unittest.mock import patch

from src.push_notifications import (
    PushNotificationService,
    PushSubscriptionStore,
)


class PushNotificationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = PushSubscriptionStore(
            os.path.join(self.directory.name, "subscriptions.json")
        )
        self.service = PushNotificationService(self.store)

    def tearDown(self):
        self.directory.cleanup()

    def test_subscription_round_trip(self):
        subscription = {
            "endpoint": "https://push.example/subscription",
            "keys": {"p256dh": "key", "auth": "auth"},
        }
        self.service.subscribe(subscription)

        self.assertEqual(self.store.all(), [subscription])

        self.service.unsubscribe(subscription["endpoint"])
        self.assertEqual(self.store.all(), [])

    def test_sends_push_with_vapid_configuration(self):
        subscription = {
            "endpoint": "https://push.example/subscription",
            "keys": {"p256dh": "key", "auth": "auth"},
        }
        self.store.subscribe(subscription)

        with (
            patch.dict(
                os.environ,
                {
                    "VAPID_PUBLIC_KEY": "public",
                    "VAPID_PRIVATE_KEY": "private",
                    "VAPID_SUBJECT": "mailto:test@example.com",
                },
            ),
            patch("src.push_notifications.webpush") as webpush,
        ):
            self.service.send({
                "id": "AI-SEPARATION-123",
                "title": "Cảnh báo gà tách đàn",
                "description": "Phát hiện 1 con gà tách đàn.",
                "category": "ai",
            })

        webpush.assert_called_once()
        payload = json.loads(webpush.call_args.kwargs["data"])
        self.assertEqual(payload["title"], "Cảnh báo gà tách đàn")
        self.assertEqual(payload["url"], "/?page=notifications")
        self.assertEqual(
            webpush.call_args.kwargs["vapid_claims"],
            {"sub": "mailto:test@example.com"},
        )

    def test_does_not_send_when_vapid_is_not_configured(self):
        with (
            patch.dict(
                os.environ,
                {"VAPID_PUBLIC_KEY": "", "VAPID_PRIVATE_KEY": ""},
            ),
            patch("src.push_notifications.webpush") as webpush,
        ):
            self.service.send({"title": "Test"})

        webpush.assert_not_called()

    def test_duplicate_notification_id_is_sent_once(self):
        subscription = {
            "endpoint": "https://push.example/subscription",
            "keys": {"p256dh": "key", "auth": "auth"},
        }
        self.store.subscribe(subscription)
        notification = {
            "id": "AI-SEPARATION-123",
            "title": "Cảnh báo gà tách đàn",
        }

        with (
            patch.dict(
                os.environ,
                {
                    "VAPID_PUBLIC_KEY": "public",
                    "VAPID_PRIVATE_KEY": "private",
                },
            ),
            patch("src.push_notifications.webpush") as webpush,
        ):
            self.service.send(notification)
            self.service.send(notification)

        webpush.assert_called_once()

    def test_missing_private_key_file_is_not_configured(self):
        with patch.dict(
            os.environ,
            {
                "VAPID_PUBLIC_KEY": "public",
                "VAPID_PRIVATE_KEY": "",
                "VAPID_PRIVATE_KEY_FILE": os.path.join(
                    self.directory.name,
                    "missing.pem",
                ),
            },
        ):
            self.assertFalse(self.service.is_configured())

    def test_invalid_vapid_subject_falls_back_to_safe_subject(self):
        with patch.dict(
            os.environ,
            {
                "VAPID_SUBJECT": 'mailto:admin@example.com"hienk5867@gmail.com"',
            },
        ):
            self.assertEqual(
                self.service.subject(),
                "mailto:admin@localhost",
            )


if __name__ == "__main__":
    unittest.main()
