from src.behavior.models import BehaviorRecord
from src.behavior.separation_filter import SeparationFilter
from src.behavior.standing_filter import StandingFilter
from src.main_tracker.models import Track


def make_track(track_id, x, size=20):
    half_size = size // 2
    return Track(
        track_id=track_id,
        bbox=(x - half_size, -half_size, x + half_size, half_size),
        x=x,
        y=0,
        confidence=0.9,
        class_id=0,
    )


def make_record(track_id, timestamp, prediction="Normal"):
    return BehaviorRecord(
        frame=int(timestamp * 30),
        timestamp=timestamp,
        track_id=track_id,
        x=0.0,
        y=0.0,
        prediction=prediction,
        confidence=0.9,
    )


def test_standing_is_assigned_after_stable_frames_despite_small_tracking_jitter():
    standing_filter = StandingFilter()
    tracks = [make_track(1, 0), make_track(2, 30), make_track(3, 200)]

    for timestamp, jitter in ((0.0, 0), (0.5, 1), (1.0, -1), (2.1, 1)):
        tracks = [
            make_track(1, 0),
            make_track(2, 30),
            make_track(3, 200 + jitter),
        ]
        records = [
            make_record(track.track_id, timestamp, "Separation" if track.track_id == 3 else "Normal")
            for track in tracks
        ]
        standing_filter.apply(tracks, records)

    assert [record.prediction for record in records] == [
        "Standing",
        "Standing",
        "Standing",
    ]


def test_moving_standing_chicken_becomes_separation_if_still_far_from_flock():
    standing_filter = StandingFilter()
    separation_filter = SeparationFilter()
    tracks = [make_track(1, 0), make_track(2, 30), make_track(3, 200)]

    for timestamp in (0.0, 1.0, 2.1):
        records = [
            make_record(track.track_id, timestamp, "Normal")
            for track in tracks
        ]
        standing_filter.apply(tracks, records)
    assert records[2].prediction == "Standing"

    tracks = [make_track(1, 0), make_track(2, 30), make_track(3, 210)]
    records = [
        make_record(track.track_id, 2.2, "Standing")
        for track in tracks[:2]
    ]
    records.append(make_record(3, 2.2, "Normal"))

    standing_filter.apply(tracks, records)
    separation_filter.apply(tracks, records)

    assert records[2].prediction == "Separation"
