import unittest
from unittest.mock import Mock, patch

import app as app_module


class StreamPageTests(unittest.TestCase):
    def setUp(self):
        app = app_module.create_app()
        self.client = app.test_client()

    def test_stream_page_embeds_the_video_endpoint(self):
        response = self.client.get("/stream")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/html")
        self.assertIn(b'<img src="/api/video?source=0"', response.data)

    def test_stream_page_forwards_source_as_a_url_encoded_parameter(self):
        response = self.client.get("/stream?source=%3Cscript%3E")

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            b'<img src="/api/video?source=%3Cscript%3E"',
            response.data,
        )

    def test_stream_page_uses_the_largest_16_by_9_frame(self):
        response = self.client.get("/stream")

        self.assertIn(b"width:min(100vw,177.78vh)", response.data)
        self.assertIn(b"height:min(100vh,56.25vw)", response.data)
        self.assertIn(b"aspect-ratio:16/9", response.data)
        self.assertIn(b"object-fit:contain", response.data)

    def test_webcam_requests_16_by_9_capture_resolution(self):
        class FakeCapture:
            def __init__(self):
                self.resolution = {}
                self.requests = []

            def isOpened(self):
                return True

            def set(self, property_id, value):
                self.requests.append((property_id, value))
                self.resolution[property_id] = value
                return True

            def get(self, property_id):
                return self.resolution.get(property_id, 0)

            def read(self):
                return False, None

            def release(self):
                pass

        capture = FakeCapture()
        service = app_module.InferenceService("detector.pt", "behavior.pt")
        service.source = 0

        with (
            patch.object(app_module.cv2, "VideoCapture", return_value=capture),
            patch.object(app_module, "ChickenPipeline"),
        ):
            service._run()

        self.assertEqual(
            capture.requests,
            [
                (app_module.cv2.CAP_PROP_FRAME_WIDTH, 1280),
                (app_module.cv2.CAP_PROP_FRAME_HEIGHT, 720),
            ],
        )

    def test_inference_updates_ai_behavior_notifications(self):
        class FakeCapture:
            def __init__(self):
                self.read_count = 0

            def isOpened(self):
                return True

            def read(self):
                self.read_count += 1
                return (True, object()) if self.read_count == 1 else (False, None)

            def release(self):
                pass

        class FakePipeline:
            def __init__(self, detector_model, behavior_model):
                self.status_manager = Mock()
                self.status_manager.snapshot.return_value = {
                    "chickens": [{"behavior": "Standing"}]
                }

            def process(self, frame):
                return frame

        class FakeEncoded:
            def tobytes(self):
                return b"jpeg"

        service = app_module.InferenceService("detector.pt", "behavior.pt")
        service.behavior_notifications.update = Mock()

        with (
            patch.object(app_module, "ChickenPipeline", FakePipeline),
            patch.object(app_module.cv2, "VideoCapture", return_value=FakeCapture()),
            patch.object(app_module.cv2, "imencode", return_value=(True, FakeEncoded())),
        ):
            service._run()

        service.behavior_notifications.update.assert_called_once_with(
            {"chickens": [{"behavior": "Standing"}]},
            b"jpeg",
        )

    def test_saves_detected_frame_with_ai_notification(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            service = app_module.InferenceService("detector.pt", "behavior.pt")
            service.notification_image_dir = app_module.Path(directory)
            notification = {"id": "AI-SEPARATION-123"}

            with patch.object(app_module, "save_notification") as save:
                service._save_behavior_notification(notification, b"jpeg-data")

            self.assertEqual(
                notification["imageUrl"],
                "/api/notifications/images/AI-SEPARATION-123.jpg",
            )
            self.assertEqual(
                (service.notification_image_dir / "AI-SEPARATION-123.jpg").read_bytes(),
                b"jpeg-data",
            )
            save.assert_called_once_with(notification)

    def test_serves_saved_ai_notification_image(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            app = app_module.create_app()
            service = app.config["inference_service"]
            service.notification_image_dir = app_module.Path(directory)
            (service.notification_image_dir / "AI-SEPARATION-123.jpg").write_bytes(
                b"jpeg-data"
            )

            response = app.test_client().get(
                "/api/notifications/images/AI-SEPARATION-123.jpg"
            )
            response_data = response.data
            response.close()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/jpeg")
        self.assertEqual(response_data, b"jpeg-data")


if __name__ == "__main__":
    unittest.main()
