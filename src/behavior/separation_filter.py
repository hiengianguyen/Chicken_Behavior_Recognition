import math
import statistics


class SeparationFilter:
    NEIGHBOR_DISTANCE_SCALE = 2.5
    ENTER_DISTANCE_SCALE = 4.0
    EXIT_DISTANCE_SCALE = 3.0

    def __init__(self):
        self.separated_track_ids = set()

    def apply(self, tracks, records):
        tracks_by_id = {int(track.track_id): track for track in tracks}
        components = self._components(tracks)
        flock_components = [component for component in components if len(component) > 1]
        previous_separated = self.separated_track_ids
        separated = set()

        if flock_components:
            main_flock = max(flock_components, key=len)
            center_x = statistics.mean(tracks_by_id[track_id].x for track_id in main_flock)
            center_y = statistics.mean(tracks_by_id[track_id].y for track_id in main_flock)
            flock_scale = statistics.median(
                self._body_scale(tracks_by_id[track_id]) for track_id in main_flock
            )

            for component in components:
                if len(component) != 1:
                    continue

                track_id = next(iter(component))
                track = tracks_by_id[track_id]
                distance = math.hypot(track.x - center_x, track.y - center_y)
                scale = (self._body_scale(track) + flock_scale) / 2
                threshold_scale = (
                    self.EXIT_DISTANCE_SCALE
                    if track_id in previous_separated
                    else self.ENTER_DISTANCE_SCALE
                )

                if distance > threshold_scale * scale:
                    separated.add(track_id)

        for record in records:
            track_id = int(record.track_id)

            if track_id in separated:
                if record.prediction == "Standing":
                    continue
                if record.prediction != "Separation":
                    record.confidence = 0.0
                record.prediction = "Separation"
            elif record.prediction == "Separation":
                record.prediction = "Normal"
                record.confidence = 0.0

        self.separated_track_ids = separated
        return records

    def _components(self, tracks):
        tracks_by_id = {int(track.track_id): track for track in tracks}
        remaining = set(tracks_by_id)
        components = []

        while remaining:
            root = remaining.pop()
            component = {root}
            pending = [root]

            while pending:
                current_id = pending.pop()
                current = tracks_by_id[current_id]

                for candidate_id in tuple(remaining):
                    candidate = tracks_by_id[candidate_id]
                    distance = math.hypot(
                        current.x - candidate.x,
                        current.y - candidate.y,
                    )
                    neighbor_distance = self.NEIGHBOR_DISTANCE_SCALE * (
                        self._body_scale(current) + self._body_scale(candidate)
                    ) / 2

                    if distance <= neighbor_distance:
                        remaining.remove(candidate_id)
                        component.add(candidate_id)
                        pending.append(candidate_id)

            components.append(component)

        return components

    @staticmethod
    def _body_scale(track):
        x1, y1, x2, y2 = track.bbox
        width = max(float(x2 - x1), 1.0)
        height = max(float(y2 - y1), 1.0)
        return math.sqrt(width * height)
