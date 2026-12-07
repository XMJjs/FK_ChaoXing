import configparser
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from api.base import SessionManager
from api.config import GlobalConst
import solo_config
from solo import _parse_cookies, list_courses
from solo_gui import SoloWindow, worker_command


class SoloDesktopTests(unittest.TestCase):
    def test_desktop_has_no_scheduler_controls_or_polling(self):
        self.assertFalse(hasattr(SoloWindow, "_poll_schedule"))
        self.assertFalse(hasattr(SoloWindow, "_parse_windows"))
        self.assertFalse(hasattr(SoloWindow, "schedule_windows"))

    def test_desktop_has_no_multi_profile_configuration_or_controls(self):
        self.assertEqual(set(solo_config.DEFAULTS), {"common", "tiku", "notification", "homework"})
        for section, defaults in solo_config.DEFAULTS.items():
            for key in defaults:
                self.assertNotIn("profile", key.lower(), f"{section}.{key}")
        source = (Path(__file__).resolve().parents[1] / "solo_gui.py").read_text(encoding="utf-8")
        for marker in (
            "config_profiles", "list_profiles", "save_profile", "load_profile",
            "profile_id", "profile_name", "配置档案", "多档案",
        ):
            self.assertNotIn(marker, source)
        self.assertFalse(any("profile" in name.lower() for name in dir(SoloWindow)))

    def test_cookie_text_is_split_without_truncating_values(self):
        self.assertEqual(
            _parse_cookies("a=1; token=x=y; empty= "),
            {"a": "1", "token": "x=y", "empty": ""},
        )

    def test_source_and_frozen_worker_commands(self):
        with patch.object(sys, "frozen", False, create=True):
            command = worker_command("--solo-courses", Path("a b/config.ini"))
        self.assertEqual(Path(command[1]).name, "solo.py")
        with patch.object(sys, "frozen", True, create=True):
            command = worker_command("--solo-worker", Path("a b/config.ini"))
        self.assertEqual(command[1], "--solo-worker")
        self.assertEqual(command[-1], str(Path("a b/config.ini")))

    def test_source_course_worker_returns_structured_missing_account_error(self):
        with tempfile.TemporaryDirectory(prefix="solo test ") as temp_dir:
            root = Path(temp_dir)
            config = root / "config.ini"
            config.write_text("[common]\nuse_cookies=false\n", encoding="utf-8")
            output = root / "result.json"
            result = subprocess.run(
                worker_command("--solo-courses", config) + ["--courses-output", str(output)],
                cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIsNone(json.loads(output.read_text(encoding="utf-8"))["courses"])

    def test_actual_login_course_decoder_and_cookie_propagation(self):
        for cookie_mode in (False, True):
            with self.subTest(cookie_mode=cookie_mode), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                config = configparser.ConfigParser()
                config["common"] = {
                    "username": "student", "password": "secret",
                    "use_cookies": str(cookie_mode),
                    "cookies": "_uid=student; token=x=y" if cookie_mode else "",
                }
                config_path = root / "config.ini"
                with config_path.open("w", encoding="utf-8") as stream:
                    config.write(stream)
                calls = []
                html = """<div class="course" id="c" info="i" roleid="3">
                <input class="clazzId" value="class-1"><input class="courseId" value="123">
                <a href="/course?cpi=cp&amp;x=1"></a><span class="course-name" title="课程"></span>
                <p class="color3" title="教师"></p></div>"""

                def post(session, url, **kwargs):
                    calls.append(url)
                    if url.endswith("fanyalogin"):
                        self.assertNotEqual(kwargs["data"]["password"], "secret")
                        session.cookies.set("_uid", "student")
                        return Mock(status_code=200, json=lambda: {"status": True})
                    self.assertEqual(session.cookies.get("_uid"), "student")
                    return Mock(status_code=200, text=html)

                def get(session, url, **kwargs):
                    self.assertEqual(session.cookies.get("_uid"), "student")
                    return Mock(status_code=200, text="")

                with patch.object(SessionManager, "_instance", None), \
                     patch.object(GlobalConst, "COOKIES_PATH", str(root / "cookies.txt")), \
                     patch.object(requests.Session, "post", post), \
                     patch.object(requests.Session, "get", get):
                    output = root / "result.json"
                    code = list_courses(config_path, output)
                self.assertEqual(code, 0)
                courses = json.loads(output.read_text(encoding="utf-8"))["courses"]
                self.assertEqual(courses[0]["courseId"], "123")
                self.assertEqual(courses[0]["teacher"], "教师")
                self.assertEqual(any("fanyalogin" in call for call in calls), not cookie_mode)

    def test_account_course_fetch_logs_in_and_emits_json(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.ini"
            config = configparser.ConfigParser()
            config["common"] = {
                "username": "student",
                "password": "secret",
                "use_cookies": "false",
                "cookies": "",
            }
            with config_path.open("w", encoding="utf-8") as output:
                config.write(output)

            class Client:
                def __init__(self, account):
                    self.account = account
                    self.login_args = []

                def login(self, login_with_cookies=False):
                    self.login_args.append(login_with_cookies)
                    return {"status": True, "msg": "ok"}

                def get_course_list(self):
                    return [{"courseId": "123", "clazzId": "c1", "title": "课程"}]

            result_path = Path(temp_dir) / "courses.json"
            with patch.object(SessionManager, "_instance", None), \
                 patch.object(GlobalConst, "COOKIES_PATH", "cookies.txt"), \
                 patch("api.base.Chaoxing", Client):
                result = list_courses(config_path, result_path)

            self.assertEqual(result, 0)
            payload = json.loads(result_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["courses"][0]["courseId"], "123")


if __name__ == "__main__":
    unittest.main()
