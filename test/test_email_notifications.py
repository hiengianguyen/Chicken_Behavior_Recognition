import json
import os
import tempfile
import unittest
from unittest.mock import patch

from src.email_notifications import EmailNotificationService


class FakeEmailResponse:
    def __enter__(self):
        return self

    def __exit__(self, _exc_type, _exc_value, _traceback):
        return False


class EmailNotificationTests(unittest.TestCase):
    def setUp(self):
        self.service = EmailNotificationService()

    def test_sends_notification_email_once(self):
        notification = {
            "id": "AI-SEPARATION-123",
            "title": "Cảnh báo gà tách đàn",
            "description": "Phát hiện 1 con gà tách đàn.",
            "timestamp": "08:53 - 11/12/2026",
        }
        env = {
            "BREVO_API_KEY": "test-key",
            "BREVO_FROM_EMAIL": "alerts@example.com",
            "BREVO_FROM_NAME": "Poultry AI",
            "NOTIFICATION_EMAIL_TO": "owner@example.com",
        }

        with (
            patch.dict(os.environ, env, clear=True),
            patch(
                "src.email_notifications.urllib.request.urlopen",
                return_value=FakeEmailResponse(),
            ) as urlopen,
        ):
            self.assertTrue(self.service.send(notification))
            self.assertFalse(self.service.send(notification))

        urlopen.assert_called_once()
        outbound_request = urlopen.call_args.args[0]
        payload = json.loads(outbound_request.data)
        self.assertEqual(payload["subject"], "Cảnh báo gà tách đàn")
        self.assertEqual(payload["to"], [{"email": "owner@example.com"}])
        self.assertIn("Phát hiện 1 con gà tách đàn.", payload["textContent"])

    def test_escapes_notification_html(self):
        with patch.dict(
            os.environ,
            {
                "BREVO_API_KEY": "test-key",
                "BREVO_FROM_EMAIL": "alerts@example.com",
                "NOTIFICATION_EMAIL_TO": "owner@example.com",
            },
            clear=True,
        ):
            message = self.service._message({
                "title": "<script>alert(1)</script>",
                "description": "<b>danger</b>",
            })

        self.assertIn("&lt;script&gt;", message["htmlContent"])
        self.assertNotIn("<script>", message["htmlContent"])

    def test_prefers_resend_when_configured(self):
        notification = {
            "id": "AI-STANDING-123",
            "title": "Cảnh báo gà đứng im",
            "description": "Phát hiện 1 con gà đứng im.",
        }
        env = {
            "RESEND_API_KEY": "test-resend-key",
            "RESEND_FROM_EMAIL": "Resend <onboarding@resend.dev>",
            "NOTIFICATION_EMAIL_TO": "owner@example.com",
            "BREVO_API_KEY": "test-brevo-key",
            "BREVO_FROM_EMAIL": "alerts@example.com",
        }

        with (
            patch.dict(os.environ, env, clear=True),
            patch(
                "src.email_notifications.urllib.request.urlopen",
                return_value=FakeEmailResponse(),
            ) as urlopen,
        ):
            self.assertTrue(self.service.send(notification))

        outbound_request = urlopen.call_args.args[0]
        payload = json.loads(outbound_request.data)
        self.assertEqual(outbound_request.get_header("User-agent"), "ChickenCareAI/1.0")
        self.assertEqual(outbound_request.full_url, "https://api.resend.com/emails")
        self.assertEqual(payload["from"], "Resend <onboarding@resend.dev>")
        self.assertEqual(payload["to"], ["owner@example.com"])

    def test_adds_detected_image_as_inline_attachment(self):
        with tempfile.TemporaryDirectory() as directory:
            service = EmailNotificationService(directory)
            image_path = service.notification_image_dir / "AI-SEPARATION-123.jpg"
            image_path.write_bytes(b"jpeg-data")
            notification = {
                "id": "AI-SEPARATION-123",
                "title": "Cảnh báo gà tách đàn",
                "description": "Phát hiện 1 con gà tách đàn.",
                "imageUrl": "/api/notifications/images/AI-SEPARATION-123.jpg",
            }
            env = {
                "RESEND_API_KEY": "test-resend-key",
                "RESEND_FROM_EMAIL": "Resend <onboarding@resend.dev>",
                "NOTIFICATION_EMAIL_TO": "owner@example.com",
            }

            with (
                patch.dict(os.environ, env, clear=True),
                patch(
                    "src.email_notifications.urllib.request.urlopen",
                    return_value=FakeEmailResponse(),
                ) as urlopen,
            ):
                self.assertTrue(service.send(notification))

        payload = json.loads(urlopen.call_args.args[0].data)
        self.assertIn("cid:chickencare-detection", payload["html"])
        self.assertEqual(
            payload["attachments"][0]["content"],
            "anBlZy1kYXRh",
        )
        self.assertEqual(
            payload["attachments"][0]["content_id"],
            "chickencare-detection",
        )

    def test_sends_email_without_image_if_file_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            service = EmailNotificationService(directory)
            notification = {
                "id": "AI-SEPARATION-123",
                "title": "Cảnh báo gà tách đàn",
                "imageUrl": "/api/notifications/images/AI-SEPARATION-123.jpg",
            }
            env = {
                "RESEND_API_KEY": "test-resend-key",
                "RESEND_FROM_EMAIL": "Resend <onboarding@resend.dev>",
                "NOTIFICATION_EMAIL_TO": "owner@example.com",
            }

            with (
                patch.dict(os.environ, env, clear=True),
                patch(
                    "src.email_notifications.urllib.request.urlopen",
                    return_value=FakeEmailResponse(),
                ) as urlopen,
            ):
                self.assertTrue(service.send(notification))

        payload = json.loads(urlopen.call_args.args[0].data)
        self.assertNotIn("attachments", payload)


if __name__ == "__main__":
    unittest.main()
