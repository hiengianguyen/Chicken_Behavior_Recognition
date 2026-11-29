import pandas as pd

from src.behavior.exporter import BehaviorExporter
from src.behavior.models import BehaviorRecord


def test_export_uses_training_feature_schema(tmp_path):
    record = BehaviorRecord(
        frame=3,
        timestamp=0.1,
        track_id=7,
        x=10.0,
        y=20.0,
        speed=2.0,
        acceleration=0.5,
        direction=1.0,
        standing_time=0.0,
    )
    output_path = tmp_path / "behavior.csv"

    BehaviorExporter([record]).export_csv(output_path)

    df = pd.read_csv(output_path)

    assert list(df.columns) == BehaviorExporter.COLUMNS
    assert len(df.columns) == 10
    assert df.loc[0, "separation_time"] == 0.0
    assert record.to_feature() == [0.1, 7, 10.0, 20.0, 2.0, 0.5, 1.0, 0.0, 0.0]
