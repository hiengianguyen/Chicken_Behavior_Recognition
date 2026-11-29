import math


class StandingFilter:
    STATIONARY_DURATION_SECONDS = 2.0
    MOVEMENT_TOLERANCE_SCALE = 0.15
    MIN_MOVEMENT_TOLERANCE = 2.0

    def __init__(self):
        self.track_states = {}

    def apply(self, tracks, records):
        records_by_id = {int(record.track_id): record for record in records}
        active_ids = {int(track.track_id) for track in tracks}

        for track_id in self.track_states.keys() - active_ids:
            del self.track_states[track_id]

        for track in tracks:
            track_id = int(track.track_id)
            record = records_by_id.get(track_id)
            if record is None:
                continue

            timestamp = float(record.timestamp)
            tolerance = max(
                self.MIN_MOVEMENT_TOLERANCE,
                self._body_scale(track) * self.MOVEMENT_TOLERANCE_SCALE,
            )
            state = self.track_states.get(track_id)
            was_standing = bool(state and state["standing"])

            if state is None or timestamp < state["since"]:
                state = {
                    "anchor_x": float(track.x),
                    "anchor_y": float(track.y),
                    "since": timestamp,
                    "standing": False,
                }
            else:
                displacement = math.hypot(
                    float(track.x) - state["anchor_x"],
                    float(track.y) - state["anchor_y"],
                )
                if displacement > tolerance:
                    state.update(
                        anchor_x=float(track.x),
                        anchor_y=float(track.y),
                        since=timestamp,
                        standing=False,
                    )
                elif timestamp - state["since"] >= self.STATIONARY_DURATION_SECONDS:
                    state["standing"] = True

            if state["standing"]:
                if record.prediction != "Standing":
                    record.confidence = 0.0
                record.prediction = "Standing"
            elif was_standing and record.prediction == "Standing":
                record.prediction = "Normal"
                record.confidence = 0.0

            self.track_states[track_id] = state

        return records

    @staticmethod
    def _body_scale(track):
        x1, y1, x2, y2 = track.bbox
        width = max(float(x2 - x1), 1.0)
        height = max(float(y2 - y1), 1.0)
        return math.sqrt(width * height)
