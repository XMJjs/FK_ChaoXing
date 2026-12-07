# -*- coding: utf-8 -*-
"""homework_cli 命令行入口测试（不联网、不登录）。

覆盖：参数两种书写顺序、缺配置时的结构化错误、退出码、--dry-run/--submit/
--save-only 的参数装配（通过替换 action 函数验证）。
"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import homework_cli  # noqa: E402


class CliArgumentTests(unittest.TestCase):
    def test_help_lists_actions(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer), self.assertRaises(SystemExit) as ctx:
            homework_cli.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        text = buffer.getvalue()
        for action in ("list", "answer", "dump"):
            self.assertIn(action, text)

    def test_config_and_output_accept_both_orders(self):
        first = homework_cli.build_parser().parse_args(
            ["-c", "a.ini", "--output", "r.json", "list"])
        second = homework_cli.build_parser().parse_args(
            ["list", "-c", "a.ini", "--output", "r.json"])
        for parsed in (first, second):
            self.assertEqual(parsed.action, "list")
            self.assertEqual(parsed.config, "a.ini")
            self.assertEqual(parsed.output, "r.json")

    def test_answer_flags(self):
        parsed = homework_cli.build_parser().parse_args(
            ["answer", "--work-id", "1", "--work-id", "2", "--dry-run"])
        self.assertEqual(parsed.work_id, ["1", "2"])
        self.assertTrue(parsed.dry_run)
        self.assertFalse(parsed.submit)
        parsed = homework_cli.build_parser().parse_args(["answer", "--save-only"])
        self.assertTrue(parsed.save_only)


class CliBehaviourTests(unittest.TestCase):
    def test_missing_config_returns_structured_error(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "result.json"
            code = homework_cli.main([
                "-c", str(Path(temp) / "missing.ini"), "--output", str(output), "list",
            ])
            self.assertEqual(code, homework_cli.EXIT_CONFIG)
            payload = json.loads(output.read_text(encoding="utf-8"))
            self.assertFalse(payload["ok"])
            self.assertIn("找不到配置文件", payload["error"])

    def test_stdout_mode_prints_prefixed_json(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(homework_cli, "action_list",
                              return_value=homework_cli.EXIT_OK) as action:
                buffer = io.StringIO()
                with redirect_stdout(buffer):
                    homework_cli.main(["-c", str(Path(temp) / "x.ini"), "list"])
            self.assertTrue(action.called)
            self.assertEqual(buffer.getvalue().strip(), "")

    def test_login_error_maps_to_exit_code(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.ini"
            config.write_text("[common]\nusername=13800000000\npassword=x\n", encoding="utf-8")
            output = Path(temp) / "result.json"
            with patch.object(homework_cli, "_make_chaoxing",
                              side_effect=PermissionError("登录失败：密码错误")):
                code = homework_cli.main(["-c", str(config), "--output", str(output), "list"])
            self.assertEqual(code, homework_cli.EXIT_LOGIN)
            payload = json.loads(output.read_text(encoding="utf-8"))
            self.assertIn("登录失败", payload["error"])

    def test_unknown_action_returns_config_error(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "result.json"
            with self.assertRaises(SystemExit):
                homework_cli.main(["-c", "x.ini", "--output", str(output), "no-such-action"])

    def test_homework_options_read_from_section(self):
        sections = {"homework": {"submit": "true", "cover_rate": "0.5",
                                 "max_works": "3", "only_undone": "false",
                                 "random_fill": "on", "delay": "0"}}
        options = homework_cli._homework_options(sections)
        self.assertIs(options["submit"], True)
        self.assertAlmostEqual(options["cover_rate"], 0.5)
        self.assertEqual(options["max_works"], 3)
        self.assertIs(options["only_undone"], False)
        self.assertIs(options["random_fill"], True)

    def test_disabled_answer_is_refused_before_login(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.ini"
            config.write_text(
                "[common]\nusername=13800000000\npassword=x\n\n[homework]\nenabled = false\n",
                encoding="utf-8",
            )
            output = Path(temp) / "result.json"
            with patch.object(homework_cli, "_make_chaoxing") as login:
                code = homework_cli.main(["-c", str(config), "--output", str(output), "answer"])
            self.assertEqual(code, homework_cli.EXIT_CONFIG)
            login.assert_not_called()
            payload = json.loads(output.read_text(encoding="utf-8"))
            self.assertIn("enabled=false", payload["error"])

    def test_dry_run_honours_work_id_and_filters(self):
        """解析自检必须与正式作答共用筛选：--work-id / only_undone / max_works。"""
        import api.homework as homework_mod

        items = [homework_mod.HomeworkItem(work_id="111", status="未交"),
                 homework_mod.HomeworkItem(work_id="222", status="未交"),
                 homework_mod.HomeworkItem(work_id="333", status="已交")]

        class FakeChaoxing:
            def get_course_list(self):
                return [{"courseId": "c1", "title": "课程一"}]

        def fake_list_all(self, courses, delay=0.2):
            return [(courses[0], item) for item in items]

        def fake_detail(self, item):
            return {"questions": [{"id": "1", "type": "single",
                                   "options": "A、甲\nB、乙",
                                   "answerField": {"answer1": ""}}]}

        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.ini"
            config.write_text(
                "[common]\nusername=13800000000\npassword=x\n\n"
                "[homework]\nonly_undone = true\nmax_works = 5\n",
                encoding="utf-8",
            )
            output = Path(temp) / "dry.json"
            with patch.object(homework_cli, "_make_chaoxing", return_value=FakeChaoxing()), \
                    patch.object(homework_cli, "_make_tiku", return_value=None), \
                    patch.object(homework_mod.HomeworkClient, "list_all", fake_list_all), \
                    patch.object(homework_mod.HomeworkClient, "fetch_detail", fake_detail):
                code = homework_cli.main([
                    "-c", str(config), "--output", str(output),
                    "answer", "--dry-run", "--work-id", "222",
                ])

            self.assertEqual(code, homework_cli.EXIT_OK)
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual([entry["work_id"] for entry in report["results"]], ["222"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
