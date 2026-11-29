from src.behavior.models import BehaviorRecord
from src.behavior.separation_filter import SeparationFilter
from src.main_tracker.models import Track


def make_track(track_id, x, y=0, size=20):
    half_size = size // 2
    return Track(
        track_id=track_id,
        bbox=(x - half_size, y - half_size, x + half_size, y + half_size),
        x=x,
        y=y,
        confidence=0.9,
        class_id=0,
    )


def make_record(track_id, x, y=0, prediction="Separation"):
    return BehaviorRecord(
        frame=0,
        timestamp=0.0,
        track_id=track_id,
        x=x,
        y=y,
        prediction=prediction,
        confidence=0.9,
    )


def test_only_isolated_single_chicken_is_labeled_separation():
    tracks = [
        make_track(1, 0),
        make_track(2, 30),
        make_track(3, 200),
    ]
    records = [make_record(track.track_id, track.x) for track in tracks]

    SeparationFilter().apply(tracks, records)

    assert [record.prediction for record in records] == [
        "Normal",
        "Normal",
        "Separation",
    ]


def test_separated_cluster_is_not_labeled_separation():
    tracks = [
        make_track(1, 0),
        make_track(2, 30),
        make_track(3, 250),
        make_track(4, 280),
    ]
    records = [make_record(track.track_id, track.x) for track in tracks]

    SeparationFilter().apply(tracks, records)

    assert all(record.prediction == "Normal" for record in records)


def test_separation_persists_while_distant_then_clears_when_rejoining():
    separation_filter = SeparationFilter()
    flock = [make_track(1, 0), make_track(2, 30)]
    isolated = make_track(3, 110)
    records = [make_record(track.track_id, track.x) for track in flock + [isolated]]

    separation_filter.apply(flock + [isolated], records)
    assert records[2].prediction == "Separation"

    isolated = make_track(3, 90)
    records = [make_record(track.track_id, track.x, prediction="Normal") for track in flock + [isolated]]
    separation_filter.apply(flock + [isolated], records)
    assert records[2].prediction == "Separation"

    isolated = make_track(3, 70)
    records = [make_record(track.track_id, track.x) for track in flock + [isolated]]
    separation_filter.apply(flock + [isolated], records)
    assert records[2].prediction == "Normal"


def test_standing_takes_priority_but_separation_returns_when_it_moves():
    separation_filter = SeparationFilter()
    tracks = [
        make_track(1, 0),
        make_track(2, 30),
        make_track(3, 200),
    ]
    records = [
        make_record(track.track_id, track.x, prediction="Standing")
        for track in tracks
    ]

    separation_filter.apply(tracks, records)

    assert all(record.prediction == "Standing" for record in records)
    assert 3 in separation_filter.separated_track_ids

    isolated = make_track(3, 210)
    tracks = [*tracks[:2], isolated]
    records = [
        make_record(track.track_id, track.x, prediction="Standing")
        for track in tracks[:2]
    ]
    records.append(make_record(3, isolated.x, prediction="Normal"))

    separation_filter.apply(tracks, records)

    assert records[2].prediction == "Separation"
