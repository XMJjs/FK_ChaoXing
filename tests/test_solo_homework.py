# -*- coding: utf-8 -*-
"""桌面端「作业答题」标签页测试（真实 Tk 窗口，无真实网络）。

覆盖：标签页存在、初始按钮禁用、列表结果渲染、命令装配（--work-id/--save-only/
--submit/--dry-run）、总开关生效、结果摘要输出。
"""
import json
import os
import queue
import shutil
import sys
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import solo_config  # noqa: E402
from solo_gui import SoloWindow  # noqa: E402


class DesktopHomeworkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="solo homework ")
        self.config_path = Path(self.temp.name) / "config.ini"
        shutil.copyfile(ROOT / "solo_config_template.ini", self.config_path)
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.temp.cleanup()
            self.skipTest("桌面控件测试需要可用的图形环境")
        self.root.withdraw()
        self.app = SoloWindow(self.root, self.temp.name, self.config_path)

    def tearDown(self):
        try:
            self.app.close()
        finally:
            self.temp.cleanup()

    # ---- 基础 ----
    def test_tab_exists_and_starts_disabled(self):
        titles = [self.app.tabs.tab(tab, "text") for tab in self.app.tabs.tabs()]
        self.assertIn("作业答题（测试）", titles)
        self.assertEqual(str(self.app.homework_refresh_button.cget("state")), "normal")
        for button in (self.app.homework_dry_button,
                       self.app.homework_save_button,
                       self.app.homework_submit_button):
            self.assertEqual(str(button.cget("state")), "disabled")

    def test_homework_defaults_loaded_from_config(self):
        self.assertEqual(self.app.values["homework_submit"].get(), False)
        self.assertEqual(self.app.values["homework_enabled"].get(), True)
        self.assertEqual(self.app.values["homework_cover_rate"].get(), "0.9")
        self.assertEqual(self.app.values["homework_max_works"].get(), "20")

    # ---- 列表渲染 ----
    def test_list_result_populates_tree_and_enables_actions(self):
        payload = {
            "ok": True,
            "action": "list",
            "items": [
                {"work_id": "1001", "title": "第一章作业", "course_name": "大学计算机",
                 "deadline": "2026-12-31 23:59", "status": "未交", "undone": True},
                {"work_id": "1002", "title": "第二章作业", "course_name": "大学计算机",
                 "deadline": "2026-12-20 23:59", "status": "已交", "undone": False},
            ],
        }
        self.app._show_homework_result("list", 0, payload)
        children = self.app.homework_tree.get_children()
        self.assertEqual(len(children), 2)
        values = self.app.homework_tree.item(children[0], "values")
        self.assertEqual(values[0], "大学计算机")
        self.assertEqual(values[1], "第一章作业")
        self.assertEqual(str(self.app.homework_dry_button.cget("state")), "normal")
        self.assertEqual(str(self.app.homework_submit_button.cget("state")), "normal")

    def test_list_failure_keeps_actions_disabled(self):
        self.app._show_homework_result("list", 1, {"ok": False, "error": "登录失败"})
        self.assertEqual(str(self.app.homework_dry_button.cget("state")), "disabled")
        self.assertIn("拉取失败", self.app.homework_status_var.get())
        self.assertIn("登录失败", self.app.homework_log_text.get("1.0", "end"))

    # ---- 命令装配 ----
    def test_answer_command_contains_work_ids_and_mode(self):
        self.app.homework_items = [{"work_id": "1001", "undone": True}]
        self.app.homework_tree.insert("", "end", iid="1001",
                                      values=("课程", "作业", "—", "未交"))
        self.app.homework_tree.selection_set("1001")
        with patch("solo_gui.threading.Thread") as thread, \
                patch.object(self.app, "save_config", return_value=None):
            self.app.homework_answer("save")
        command = thread.call_args.kwargs["args"][0]
        self.assertIn("--solo-homework", command)
        self.assertIn("--work-id", command)
        self.assertIn("1001", command)
        self.assertIn("--save-only", command)
        self.assertNotIn("--submit", command)

    def test_dry_run_and_submit_flags(self):
        self.app.homework_tree.insert("", "end", iid="2001", values=("c", "t", "—", "未交"))
        self.app.homework_tree.selection_set("2001")
        with patch("solo_gui.threading.Thread") as thread, \
                patch("solo_gui.messagebox.showinfo"), \
                patch.object(self.app, "save_config", return_value=None):
            self.app.homework_answer("dry")
            dry_command = thread.call_args.kwargs["args"][0]
        self.assertIn("--dry-run", dry_command)

        # 模拟上一条任务结束（线程被 mock，需要手动归还运行位）
        self.app._release_run("homework")
        with patch("solo_gui.threading.Thread") as thread, \
                patch("solo_gui.messagebox.showinfo"), \
                patch("solo_gui.messagebox.askyesno", return_value=True), \
                patch.object(self.app, "save_config", return_value=None):
            self.app.homework_answer("submit")
            submit_command = thread.call_args.kwargs["args"][0]
        self.assertIn("--submit", submit_command)

    def test_submit_requires_confirmation(self):
        self.app.homework_tree.insert("", "end", iid="3001", values=("c", "t", "—", "未交"))
        self.app.homework_tree.selection_set("3001")
        with patch("solo_gui.threading.Thread") as thread, \
                patch("solo_gui.messagebox.askyesno", return_value=False):
            self.app.homework_answer("submit")
        thread.assert_not_called()

    # ---- 总开关 ----
    def test_disabled_switch_blocks_answering(self):
        self.app.values["homework_enabled"].set(False)
        self.app.homework_items = [{"work_id": "1001", "undone": True}]
        self.app.homework_tree.insert("", "end", iid="1001", values=("c", "t", "—", "未交"))
        self.app.homework_tree.selection_set("1001")
        with patch("solo_gui.threading.Thread") as thread, \
                patch("solo_gui.messagebox.showinfo") as info:
            self.app.homework_answer("save")
        thread.assert_not_called()
        self.assertTrue(info.called)

    # ---- 结果摘要 ----
    def test_answer_result_renders_summary_lines(self):
        payload = {
            "ok": True,
            "action": "answer",
            "results": [
                {"work_id": "1001", "title": "第一章作业", "ok": True, "hit": 9,
                 "total": 10, "cover_rate": 0.9, "py_flag": "", "error": ""},
                {"work_id": "1002", "title": "第二章作业", "ok": False, "hit": 0,
                 "total": 5, "cover_rate": 0.0, "py_flag": "1", "error": "提交失败"},
            ],
        }
        self.app._show_homework_result("save", 3, payload)
        text = self.app.homework_log_text.get("1.0", "end")
        self.assertIn("第一章作业", text)
        self.assertIn("已提交", text)
        self.assertIn("提交失败", text)
        self.assertIn("完成：2 份", self.app.homework_status_var.get())

    def test_worker_collects_result_json(self):
        result_path = Path(self.temp.name) / "result.json"
        result_path.write_text(json.dumps({"ok": True, "items": []}), encoding="utf-8")

        class FakeProcess:
            returncode = 0

            def wait(self, timeout=None):
                return 0

        with patch("solo_gui.subprocess.Popen", return_value=FakeProcess()):
            self.app._homework_worker(["python", "x"], result_path, "list", 5)
        kind, code, payload = self.app.homework_results.get_nowait()
        self.assertEqual((kind, code), ("list", 0))
        self.assertTrue(payload["ok"])
        self.assertFalse(result_path.exists())


class HomeworkConfigRoundTripTests(unittest.TestCase):
    """配置落盘回归：render() 曾硬编码 common/tiku/notification，导致 [homework] 丢失。"""

    def test_save_writes_homework_section_and_reloads(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.ini"
            shutil.copyfile(ROOT / "solo_config_template.ini", path)
            loaded = solo_config.load(path)
            flat = solo_config.to_flat(loaded)
            flat["homework_submit"] = "true"
            flat["homework_cover_rate"] = "0.75"
            flat["homework_max_works"] = "5"
            flat["homework_enabled"] = "false"

            solo_config.save(path, flat, check=True, check_ai=False)

            text = path.read_text(encoding="utf-8")
            self.assertIn("[homework]", text)
            self.assertIn("submit = true", text)
            self.assertIn("cover_rate = 0.75", text)
            self.assertIn("enabled = false", text)

            reloaded = solo_config.load(path)
            self.assertEqual(reloaded["homework"]["submit"], "true")
            self.assertEqual(reloaded["homework"]["cover_rate"], "0.75")
            self.assertEqual(reloaded["homework"]["max_works"], "5")
            self.assertEqual(reloaded["homework"]["enabled"], "false")

    def test_legacy_config_without_homework_still_loads_and_saves(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "legacy.ini"
            path.write_text("[common]\nusername=13800000000\npassword=x\n"
                            "jobs=1\nspeed=1\n\n[tiku]\nprovider=\n", encoding="utf-8")
            loaded = solo_config.load(path)
            self.assertEqual(loaded["homework"]["submit"], "false")
            self.assertEqual(loaded["homework"]["enabled"], "true")

            flat = solo_config.to_flat(loaded)
            solo_config.save(path, flat, check=True, check_ai=False)
            self.assertIn("[homework]", path.read_text(encoding="utf-8"))


class DesktopMutualExclusionTests(unittest.TestCase):
    """课程任务与作业答题共用运行位：双向拦截、快速重复、失败后恢复。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="solo lock ")
        self.config_path = Path(self.temp.name) / "config.ini"
        shutil.copyfile(ROOT / "solo_config_template.ini", self.config_path)
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.temp.cleanup()
            self.skipTest("桌面控件测试需要可用的图形环境")
        self.root.withdraw()
        self.app = SoloWindow(self.root, self.temp.name, self.config_path)

    def tearDown(self):
        try:
            self.app.close()
        finally:
            self.temp.cleanup()

    def test_homework_blocked_while_course_runs(self):
        self.app.run_owner = "course"
        self.app.run_active = True
        with patch("solo_gui.threading.Thread") as thread, \
                patch("solo_gui.messagebox.showinfo") as info:
            self.app.homework_refresh()
        thread.assert_not_called()
        self.assertTrue(info.called)
        self.assertEqual(self.app.run_owner, "course")

    def test_course_blocked_while_homework_runs(self):
        self.app.run_owner = "homework"
        self.app.run_active = True
        with patch("solo_gui.subprocess.Popen") as popen, \
                patch("solo_gui.messagebox.showinfo") as info:
            started = self.app.start_task()
        self.assertFalse(started)
        popen.assert_not_called()
        self.assertTrue(info.called)
        self.assertEqual(self.app.run_owner, "homework")

    def test_rapid_repeat_homework_start_is_blocked(self):
        self.app.homework_tree.insert("", "end", iid="4001", values=("c", "t", "—", "未交"))
        self.app.homework_tree.selection_set("4001")
        with patch("solo_gui.threading.Thread") as thread, \
                patch("solo_gui.messagebox.showinfo") as info, \
                patch.object(self.app, "save_config", return_value=None):
            self.app.homework_answer("save")
            self.assertEqual(thread.call_count, 1)
            # 线程被 mock，运行位仍被占用 → 第二次点击必须被挡下
            self.app.homework_answer("save")
            self.assertEqual(thread.call_count, 1)
        self.assertTrue(info.called)

    def test_course_start_failure_releases_run_slot(self):
        self.app.values["course_list"].set("")
        with patch("solo_gui.messagebox.showerror"), \
                patch("solo_gui.messagebox.showinfo"):
            started = self.app.start_task()
        self.assertFalse(started)
        self.assertIsNone(self.app.run_owner)
        self.assertFalse(self.app.run_active)

    def test_homework_result_releases_run_slot(self):
        self.app.run_owner = "homework"
        self.app.run_active = True
        self.app._show_homework_result("list", 0, {"ok": True, "items": []})
        self.assertIsNone(self.app.run_owner)
        self.assertFalse(self.app.run_active)
        self.assertIsNone(self.app.homework_process)


if __name__ == "__main__":
    unittest.main(verbosity=2)
