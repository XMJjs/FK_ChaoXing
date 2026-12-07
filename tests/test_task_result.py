from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from api.log_redaction import normalize_log, read_log_tail
from api.task_result import read_result, write_result
from main import unconfirmed_chapters


class TaskResultTests(TestCase):
    def test_zero_exit_is_not_a_completion_signal(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            self.assertEqual(read_result(path, 0), ("missing_result", 0))
            write_result(path, "incomplete", 3)
            self.assertEqual(read_result(path, 0), ("incomplete", 3))
            write_result(path, "completed")
            self.assertEqual(read_result(path, 1), ("missing_result", 0))
            self.assertEqual(read_result(path, 0), ("completed", 0))

    def test_confirmation_counts_missing_locked_and_unfinished(self):
        platform = Mock()
        course = {"title": "Fixture", "courseId": "1", "clazzId": "2", "cpi": "3"}
        platform.get_course_point.return_value = {"points": [
            {"id": "locked", "need_unlock": True, "jobCount": "0"},
            {"id": "empty", "jobCount": "0"},
            {"id": "done", "has_finished": True},
            {"id": "unfinished", "jobCount": "1"},
        ]}
        self.assertEqual(unconfirmed_chapters(platform, [(course, {"missing", "locked", "empty", "done"})]), 3)

    def test_log_normalization_and_partial_tail(self):
        text = "\rTitle: 14%|####| 01:20/09:42\r\n\x1b[32mERROR\x1b[0m api_key=test-secret\n"
        self.assertEqual(normalize_log(text).strip(), "ERROR api_key=[REDACTED]")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "task.log"
            path.write_bytes(b"Cookie: x=" + b"secret" * 100 + b"\nERROR keep\n")
            self.assertEqual(read_log_tail(path, 40), "ERROR keep\n")
