from src.behavior.extractor import BehaviorExtractor
from src.behavior.exporter import BehaviorExporter

extractor = BehaviorExtractor("datasets/trajectory/test_tach_dan.csv")

records = extractor.extract()

exporter = BehaviorExporter(records)

exporter.export_csv("datasets/behavior/test_tach_dan.csv")
