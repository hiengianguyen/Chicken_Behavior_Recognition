import time


class BehaviorNotificationManager:
    DURATION_SECONDS = 30.0

    def __init__(self, save_notification, clock=None):
        self.save_notification = save_notification
        self.clock = clock or time.monotonic
        self.states = {}

    def update(self, snapshot, image_bytes=None):
        now = self.clock()
        track_behaviors = {}

        for chicken in snapshot.get("chickens", []):
            behavior = str(chicken.get("behavior", "")).lower()
            if behavior in {"standing", "separation"}:
                track_behaviors[chicken.get("track_id")] = behavior

        for behavior in ("standing", "separation"):
            current_ids = {
                track_id
                for track_id, current_behavior in track_behaviors.items()
                if current_behavior == behavior
            }
            state = self.states.get(behavior)

            if behavior == "separation" and state is not None:
                standing_ids = {
                    track_id
                    for track_id, current_behavior in track_behaviors.items()
                    if current_behavior == "standing"
                }
                current_ids |= state["track_ids"] & standing_ids

            if not current_ids:
                self.states.pop(behavior, None)
                continue

            if state is None:
                state = {
                    "since": now,
                    "triggered": False,
                    "track_ids": current_ids,
                }
                self.states[behavior] = state
            else:
                state["track_ids"] = current_ids

            if state["triggered"] or now - state["since"] < self.DURATION_SECONDS:
                continue

            notification = self._notification(behavior, len(current_ids))
            self.save_notification(notification, image_bytes)
            state["triggered"] = True

    def reset(self):
        self.states.clear()

    @staticmethod
    def _notification(behavior, count):
        labels = {
            "standing": {
                "title": "Cảnh báo gà đứng im",
                "subtitle": f"{count} con gà đứng im liên tục trong 30 giây",
                "description": (
                    f"Phát hiện {count} con gà có nhãn đứng im liên tục trong "
                    "30 giây. Hãy kiểm tra sức khỏe và môi trường chuồng."
                ),
            },
            "separation": {
                "title": "Cảnh báo gà tách đàn",
                "subtitle": f"{count} con gà tách đàn liên tục trong 30 giây",
                "description": (
                    f"Phát hiện {count} con gà có nhãn tách đàn liên tục trong "
                    "30 giây. Hãy kiểm tra vị trí và sức khỏe của đàn."
                ),
            },
        }
        label = labels[behavior]
        notification_id = f"AI-{behavior.upper()}-{int(time.time() * 1000)}"
        return {
            "id": notification_id,
            "category": "ai",
            "severity": "warning",
            "behavior": behavior,
            "chickenCount": count,
            "createdAt": time.time(),
            "title": label["title"],
            "subtitle": label["subtitle"],
            "description": label["description"],
            "timestamp": time.strftime("%H:%M - %d/%m/%Y"),
            "read": False,
        }
