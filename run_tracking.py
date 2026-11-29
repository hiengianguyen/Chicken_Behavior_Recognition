from src.tracker.pipeline import TrackingPipeline

pipeline = TrackingPipeline(
    model_path="models/best_obj.pt", video_path="datasets/videos/test_tach_dan.mp4"
)

pipeline.run(output_csv="datasets/trajectory/test_tach_dan.csv")

print("Tracking completed!")
