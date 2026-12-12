from src.core.context import AppContext

from src.main_tracker.tracker import ChickenTracker
from src.behavior.manager import BehaviorManager
from src.behavior.separation_filter import SeparationFilter
from src.behavior.standing_filter import StandingFilter
from src.predictor.predictor import BehaviorPredictor
from src.visualization.visualizer import Visualizer

from src.status.manager import StatusManager


class ChickenPipeline:

    def __init__(
        self,
        detector_model="models/yolo_best_obj.pt",
        behavior_model="models/best_model.pt",
    ):

        # Lõi

        self.context = AppContext()

        # Theo dõi

        self.tracker = ChickenTracker(model_path=detector_model)

        # Hành vi

        self.behavior_manager = BehaviorManager()

        self.predictor = BehaviorPredictor(model_path=behavior_model)
        self.standing_filter = StandingFilter()
        self.separation_filter = SeparationFilter()

        # Trạng thái

        self.status_manager = StatusManager(max_missed_frames=15)

        # Hiển thị

        self.visualizer = Visualizer()

    # Quy trình chính

    def process(self, frame):

        # Cập nhật ngữ cảnh

        self.context.update()

        # YOLO + ByteTrack

        tracks = self.track(frame)
        self.predictor.sync_tracks(track.track_id for track in tracks)

        # Trích xuất đặc trưng hành vi

        records = self.analyze(tracks)

        # Dự đoán hành vi

        records = self.predict(records)
        records = self.standing_filter.apply(tracks, records)
        records = self.separation_filter.apply(tracks, records)

        # Chuyển bản ghi sang dict
        records_dict = [r.to_dict() for r in records]

        # Cập nhật trạng thái gà

        statuses = self.status_manager.update(tracks, records_dict)

        # Vẽ khung

        self.render(frame, tracks, records)

        return frame

    # Theo dõi

    def track(self, frame):

        return self.tracker.update(frame)

    # Phân tích hành vi

    def analyze(self, tracks):

        return self.behavior_manager.update(
            self.context.frame_index, self.context.timestamp, tracks
        )

    # Dự đoán LSTM

    def predict(self, records):
        """Update predictions for each behavior record using LSTM"""
        predictions = []
        for record in records:
            result = self.predictor.update(record)
            if result:
                # Gộp kết quả dự đoán
                record.prediction = result["label"]
                record.confidence = result["confidence"]
                predictions.append(record)
            else:
                # Thêm bản ghi khi chưa có dự đoán
                predictions.append(record)
        return predictions

    # Hiển thị

    def render(self, frame, tracks, records):

        self.visualizer.draw_many(frame, tracks, records)

        self.visualizer.draw_statistics(frame, records, self.context.fps)
