import unittest

from src.behavior.notification_manager import BehaviorNotificationManager


class BehaviorNotificationManagerTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.saved = []
        self.manager = BehaviorNotificationManager(
            lambda notification, image_bytes: self.saved.append(notification),
            clock=lambda: self.now,
        )

    def snapshot(self, behaviors):
        return {
            "chickens": [
                {"track_id": index, "behavior": behavior}
                for index, behavior in enumerate(behaviors)
            ]
        }

    def test_saves_each_behavior_after_30_seconds(self):
        self.manager.update(self.snapshot(["Standing", "Separation"]))
        self.now += 29.9
        self.manager.update(self.snapshot(["Standing", "Separation"]))
        self.assertEqual(self.saved, [])

        self.now += 0.1
        self.manager.update(self.snapshot(["Standing", "Separation"]))

        self.assertEqual(len(self.saved), 2)
        self.assertEqual(
            {item["behavior"] for item in self.saved},
            {"standing", "separation"},
        )

    def test_saves_once_per_continuous_episode(self):
        self.manager.update(self.snapshot(["Standing"]))
        self.now += 30
        self.manager.update(self.snapshot(["Standing"]))
        self.manager.update(self.snapshot(["Standing"]))

        self.assertEqual(len(self.saved), 1)

    def test_resetting_behavior_restarts_the_duration(self):
        self.manager.update(self.snapshot(["Standing"]))
        self.now += 30
        self.manager.update(self.snapshot(["Normal"]))
        self.manager.update(self.snapshot(["Standing"]))
        self.now += 29.9
        self.manager.update(self.snapshot(["Standing"]))

        self.assertEqual(self.saved, [])

    def test_separation_timer_survives_a_standing_interruption(self):
        self.manager.update(self.snapshot(["Separation"]))
        self.now += 20
        self.manager.update(self.snapshot(["Standing"]))
        self.now += 10
        self.manager.update(self.snapshot(["Separation"]))

        self.assertEqual(len(self.saved), 1)
        self.assertEqual(self.saved[0]["behavior"], "separation")

    def test_separation_timer_resets_when_behavior_becomes_normal(self):
        self.manager.update(self.snapshot(["Separation"]))
        self.now += 20
        self.manager.update(self.snapshot(["Normal"]))
        self.manager.update(self.snapshot(["Separation"]))
        self.now += 9.9
        self.manager.update(self.snapshot(["Separation"]))

        self.assertEqual(self.saved, [])

    def test_notification_contains_sortable_creation_time(self):
        self.manager.update(self.snapshot(["Standing"]))
        self.now += 30
        self.manager.update(self.snapshot(["Standing"]))

        self.assertIsInstance(self.saved[0]["createdAt"], float)


if __name__ == "__main__":
    unittest.main()
