import json
import shutil
import tempfile
import tkinter as tk
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from api.timeutil import BEIJING
from solo_gui import SoloWindow


ROOT = Path(__file__).resolve().parents[1]


class DesktopHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="solo history ")
        self.config_path = Path(self.temp.name) / "config.ini"
        shutil.copyfile(ROOT / "solo_config_template.ini", self.config_path)
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.temp.cleanup()
            self.skipTest("Desktop widget tests require an available graphical display.")
        self.root.withdraw()
        self.app = SoloWindow(self.root, self.temp.name, self.config_path)
        self.app.values["username"].set("fixture")
        self.app.values["password"].set("fixture")
        self.app.values["course_list"].set("123")

    def tearDown(self):
        if self.app.process is not None:
            self.app.process.poll.return_value = 1
        self.app.close()
        self.temp.cleanup()

    def start(self, **kwargs):
        process = Mock()
        process.poll.return_value = None
        with patch("solo_gui.subprocess.Popen", return_value=process) as popen, \
             patch("solo_gui.messagebox.askyesno", return_value=True):
            started = self.app.start_task()
        return started, popen, process

    def test_start_records_running_history_and_uses_config_snapshot(self):
        self.app.values["jobs"].set("3")
        self.app.values["speed"].set("1.5")
        started, popen, _process = self.start()
        self.assertTrue(started)
        entry = self.app.history_entries[0]
        self.assertEqual(entry["status"], "running")
        self.assertEqual(entry["courses"], "123")
        self.assertEqual(entry["jobs"], "3")
        self.assertEqual(entry["speed"], "1.5")
        self.assertEqual(self.app.history_tree.get_children(), (entry["id"],))
        history = json.loads((Path(self.temp.name) / "history.json").read_text(encoding="utf-8"))
        self.assertEqual(history[0]["id"], entry["id"])

    def test_history_timestamps_use_beijing_time(self):
        fixed = datetime(2026, 11, 30, 8, 30, tzinfo=BEIJING)
        with patch("solo_gui.beijing_now", return_value=fixed):
            self.app._record_history(courses="123")
        self.assertEqual(self.app.history_entries[0]["started_at"], "2026-11-30 08:30:00")

    def test_finished_task_archives_log_and_updates_history(self):
        from api.task_result import write_result

        _started, _popen, process = self.start()
        write_result(self.app.task_log_path.with_suffix(".result.json"), "completed")
        self.app.task_log.write("fixture log line\n")
        self.app.task_log.flush()
        process.poll.return_value = 0
        process.returncode = 0
        with patch.object(self.app.root, "after"):
            self.app._poll_process()
        entry = self.app.history_entries[0]
        self.assertEqual(entry["status"], "success")
        self.assertEqual(entry["exit_code"], 0)
        self.assertTrue(entry["finished_at"])
        archived = Path(entry["log_path"])
        self.assertTrue(archived.is_file(), archived)
        self.assertEqual(archived.parent.name, "logs")
        self.assertIn("fixture log line", archived.read_text(encoding="utf-8"))
        self.assertEqual(list(Path(self.temp.name).glob(".solo-run-*.log")), [])

    def test_stop_marks_history_stopped_even_with_nonzero_exit(self):
        self.app.stop_requested = False
        _started, _popen, process = self.start()
        self.app.stop_requested = True
        process.poll.return_value = 1
        process.returncode = 1
        with patch.object(self.app.root, "after"):
            self.app._poll_process()
        self.assertEqual(self.app.history_entries[0]["status"], "stopped")

    def test_history_keeps_last_fifty_entries(self):
        for index in range(55):
            self.app._record_history(courses=str(index))
        self.assertEqual(len(self.app.history_entries), 50)
        self.assertEqual(self.app.history_entries[0]["courses"], "54")
        self.assertEqual(self.app.history_entries[-1]["courses"], "5")
        history = json.loads((Path(self.temp.name) / "history.json").read_text(encoding="utf-8"))
        self.assertEqual(len(history), 50)

    def test_rerun_restores_snapshot_before_starting(self):
        self.app.values["jobs"].set("2")
        self.app.values["speed"].set("1.25")
        _started, _popen, process = self.start()
        process.poll.return_value = 0
        process.returncode = 0
        with patch.object(self.app.root, "after"):
            self.app._poll_process()
        entry = self.app.history_entries[0]
        self.app.values["jobs"].set("9")
        self.app.values["course_list"].set("999")
        self.app.history_tree.selection_set(entry["id"])
        with patch.object(self.app, "start_task", return_value=True) as start:
            self.app.rerun_history()
        self.assertTrue(start.called)
        self.assertEqual(self.app.values["jobs"].get(), "2")
        self.assertEqual(self.app.values["speed"].get(), "1.25")
        self.assertEqual(self.app.values["course_list"].get(), "123")

    def test_force_video_time_asks_for_confirmation_before_start(self):
        self.app.values["force_video_time"].set(True)
        process = Mock()
        process.poll.return_value = None
        with patch("solo_gui.subprocess.Popen", return_value=process) as popen, \
             patch("solo_gui.messagebox.askyesno", return_value=False) as confirm:
            self.assertFalse(self.app.start_task())
            popen.assert_not_called()
        confirm.assert_called_once()
        self.assertIn("重看", confirm.call_args.args[1])

    def test_force_note_warns_and_default_does_not_replay(self):
        self.app.values["force_video_time"].set(False)
        self.assertIn("不会重看", self.app.force_note.cget("text"))
        self.app.values["force_video_time"].set(True)
        self.assertIn("0 秒重看", self.app.force_note.cget("text"))
        self.assertIn("force_video_time = false", self.config_path.read_text(encoding="utf-8"))

    def test_desktop_still_has_no_scheduler(self):
        self.assertFalse(hasattr(SoloWindow, "_poll_schedule"))
        self.assertFalse(hasattr(SoloWindow, "_parse_windows"))
        self.assertFalse(hasattr(SoloWindow, "schedule_windows"))
        self.assertNotIn("[schedule]", self.config_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
