import unittest
from unittest.mock import patch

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


if __name__ == "__main__":
    unittest.main()
