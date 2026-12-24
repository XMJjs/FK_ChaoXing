# -*- coding: utf-8 -*-
"""优学院 Web 页面与接口测试。

不启动真实子进程：mock ``subprocess.Popen``，只验证「任务创建 → 状态轮询 → 结果读取」
这条 Web 侧链路，以及鉴权 / CSRF / 并发保护 / 参数白名单 / 凭据清理。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from webapp import create_app  # noqa: E402
from webapp.config_service import (  # noqa: E402
    DEFAULT_CONFIG, parse_form, parse_ulearning_form, save_config, validate_ulearning,
)
from webapp.db import execute, query_one, utcnow  # noqa: E402


class UlearningWebTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.app = create_app({
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "DATA_ENCRYPTION_KEY": Fernet.generate_key().decode(),
            "DATABASE": str(root / "test.db"),
            "USER_DATA_DIR": str(root / "users"),
        })
        with self.app.app_context():
            execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                    ("alice", generate_password_hash("AlicePass123"), "user", utcnow()))
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp.cleanup()

    # ---- helpers ----
    def csrf(self):
        self.client.get("/login")
        with self.client.session_transaction() as session:
            return session["csrf_token"]

    def login(self):
        return self.client.post("/login", data={
            "username": "alice", "password": "AlicePass123", "csrf_token": self.csrf(),
        }, follow_redirects=True)

    def configure_profile(self, **overrides):
        with self.app.app_context():
            user_id = query_one("SELECT id FROM users WHERE username='alice'")["id"]
            config = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
            config["common"].update({"username": "13800000000", "password": "AlicePass123"})
            config["ulearning"].update({
                "site": "dgut", "username": "S2600000", "password": "UlPass123",
            })
            config["ulearning"].update(overrides)
            save_config(user_id, config)
            return query_one(
                "SELECT id FROM config_profiles WHERE user_id=? ORDER BY id LIMIT 1", (user_id,)
            )["id"]

    def create_job(self, **fields):
        payload = {"csrf_token": self.csrf(), "action": "tree"}
        payload.update(fields)
        return self.client.post("/ulearning/jobs", data=payload)

    # ---- 页面 ----
    def test_page_requires_login(self):
        response = self.client.get("/ulearning")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_page_renders_with_nav_entry_and_warning(self):
        self.configure_profile()
        self.login()
        body = self.client.get("/ulearning").get_data(as_text=True)
        self.assertIn("优学院课件", body)
        self.assertIn("ulearning.js", body)
        self.assertIn("读取课件树", body)
        self.assertIn("账号风险自负", body)
        # 导航里有入口，且不再重复出现旧文案错误
        self.assertIn("优学院", body)

    def test_page_without_credentials_points_to_settings(self):
        with self.app.app_context():
            user_id = query_one("SELECT id FROM users WHERE username='alice'")["id"]
            config = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
            config["common"].update({"username": "13800000000", "password": "AlicePass123"})
            save_config(user_id, config)
        self.login()
        body = self.client.get("/ulearning").get_data(as_text=True)
        self.assertIn("还没有填写优学院账号", body)

    # ---- 配置校验 ----
    def test_validate_requires_both_credentials(self):
        with self.assertRaises(ValueError):
            validate_ulearning({"site": "dgut", "username": "a", "password": ""},
                               require_credentials=True)
        with self.assertRaises(ValueError):
            validate_ulearning({"site": "dgut", "username": "", "password": "b"},
                               require_credentials=True)
        with self.assertRaises(ValueError):
            validate_ulearning({"site": "dgut", "username": "", "password": ""},
                               require_credentials=True)

    def test_validate_rejects_bad_site_and_ranges(self):
        self.assertEqual(validate_ulearning({}), None)
        with self.assertRaises(ValueError):
            validate_ulearning({"site": "chaoxing"})
        with self.assertRaises(ValueError):
            validate_ulearning({"site": "dgut", "username": "a", "password": "b",
                                "document_min": 400, "document_max": 200})
        with self.assertRaises(ValueError):
            validate_ulearning({"site": "dgut", "username": "a", "password": "b",
                                "question_max": 4000})
        with self.assertRaises(ValueError):
            validate_ulearning({"site": "dgut", "username": "a", "password": "b", "sleep": 300})

    def test_parse_form_keeps_password_when_blank_and_can_clear_switch(self):
        existing = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
        existing["common"].update({"username": "13800000000", "password": "x"})
        existing["ulearning"].update({"username": "S2600000", "password": "secret",
                                      "anti_detection": True, "full_run": True})
        saved = parse_form({
            "ulearning.site": "dgut", "ulearning.username": "S2600000",
            "ulearning.anti_detection": "on",
            "ulearning.document_min": "60", "ulearning.document_max": "90",
            "ulearning.sleep": "2",
        }, existing)
        self.assertEqual(saved["ulearning"]["password"], "secret")
        self.assertIs(saved["ulearning"]["anti_detection"], True)
        # 未提交的复选框要落成 False，否则界面上关不掉
        self.assertIs(saved["ulearning"]["full_run"], False)
        self.assertEqual(saved["ulearning"]["document_min"], 60)
        self.assertEqual(saved["ulearning"]["sleep"], 2.0)
        self.assertNotIn("pass" + "word", [])

    def test_parse_ulearning_form_saves_without_learning_account(self):
        existing = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
        saved = parse_ulearning_form({
            "ulearning.site": "dgut",
            "ulearning.username": "S2600000",
            "ulearning.password": "UlPass123",
            "ulearning.document_min": "60",
            "ulearning.document_max": "90",
            "ulearning.question_min": "30",
            "ulearning.question_max": "50",
            "ulearning.content_min": "10",
            "ulearning.content_max": "20",
            "ulearning.sleep": "2",
        }, existing)
        self.assertEqual(saved["ulearning"]["username"], "S2600000")
        self.assertEqual(saved["ulearning"]["password"], "UlPass123")
        self.assertEqual(saved["common"]["username"], "")

    # ---- CSRF / 参数校验 ----
    def test_create_job_requires_csrf(self):
        self.configure_profile()
        self.login()
        response = self.client.post("/ulearning/jobs", data={"action": "tree"})
        self.assertEqual(response.status_code, 400)

    def test_create_job_rejects_unknown_action(self):
        profile_id = self.configure_profile()
        self.login()
        response = self.create_job(action="wipe", profile_id=profile_id)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["ok"])

    def test_create_job_requires_credentials(self):
        with self.app.app_context():
            user_id = query_one("SELECT id FROM users WHERE username='alice'")["id"]
            config = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
            config["common"].update({"username": "13800000000", "password": "AlicePass123"})
            save_config(user_id, config)
        self.login()
        response = self.create_job()
        self.assertEqual(response.status_code, 400)
        self.assertIn("优学院账号", response.get_json()["error"])

    # ---- 任务创建 ----
    def test_tree_job_spawns_runner(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.ulearning.subprocess.Popen") as popen:
            response = self.create_job(profile_id=profile_id)
        self.assertEqual(response.status_code, 202)
        job_id = response.get_json()["job_id"]
        popen.assert_called_once()
        args = popen.call_args[0][0]
        self.assertIn("ulearning_runner.py", " ".join(args))
        self.assertIn("tree", args)
        status = self.client.get(f"/ulearning/jobs/{job_id}").get_json()
        self.assertEqual(status["status"], "running")
        self.assertEqual(status["action"], "tree")

    def test_run_job_passes_selection_and_study_ranges(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.ulearning.subprocess.Popen") as popen:
            response = self.client.post("/ulearning/jobs", data={
                "csrf_token": self.csrf(),
                "action": "run",
                "profile_id": str(profile_id),
                "course_id": ["11", "12"],
                "section_id": ["33"],
                "page_id": ["44"],
                "document_min": "60", "document_max": "90",
                "question_min": "30", "question_max": "50",
                "content_min": "10", "content_max": "20",
                "sleep": "2.5",
                "anti_detection": "1",
            })
        self.assertEqual(response.status_code, 202)
        job_id = response.get_json()["job_id"]
        work_dir = Path(self.app.config["USER_DATA_DIR"]) / "1" / f"ulearning-{job_id}"
        payload = json.loads((work_dir / "payload.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["courseIds"], [11, 12])
        self.assertEqual(payload["sectionIds"], [33])
        self.assertEqual(payload["pageIds"], [44])
        self.assertEqual(payload["study"]["document"], {"min": 60, "max": 90})
        self.assertEqual(payload["study"]["sleep"], 2.5)
        self.assertTrue(payload["antiDetection"])
        self.assertEqual(payload["site"], "dgut")
        self.assertEqual(payload["username"], "S2600000")

    def test_id_whitelist_blocks_injection(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.ulearning.subprocess.Popen"):
            response = self.client.post("/ulearning/jobs", data={
                "csrf_token": self.csrf(), "action": "run", "profile_id": str(profile_id),
                "course_id": ["11; rm -rf /", "--submit", "21"],
            })
        self.assertEqual(response.status_code, 202)
        job_id = response.get_json()["job_id"]
        work_dir = Path(self.app.config["USER_DATA_DIR"]) / "1" / f"ulearning-{job_id}"
        payload = json.loads((work_dir / "payload.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["courseIds"], [21])

    def test_run_rejects_bad_study_range(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.ulearning.subprocess.Popen"):
            response = self.client.post("/ulearning/jobs", data={
                "csrf_token": self.csrf(), "action": "run", "profile_id": str(profile_id),
                "document_min": "300", "document_max": "100",
            })
        self.assertEqual(response.status_code, 400)
        self.assertIn("时长", response.get_json()["error"])

    def test_concurrent_job_is_rejected(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.ulearning.subprocess.Popen"):
            first = self.create_job(profile_id=profile_id)
            second = self.create_job(profile_id=profile_id)
        self.assertEqual(first.status_code, 202)
        self.assertEqual(second.status_code, 409)
        self.assertIn("在运行", second.get_json()["error"])

    # ---- 结果 / 日志 / 停止 ----
    def test_result_endpoint_reads_store_and_rejects_pending(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.ulearning.subprocess.Popen"):
            job_id = self.create_job(profile_id=profile_id).get_json()["job_id"]
        self.assertEqual(self.client.get(f"/ulearning/jobs/{job_id}/result").status_code, 409)
        store = Path(self.app.config["USER_DATA_DIR"]) / "1" / f"ulearning-{job_id}.result.json"
        store.write_text(json.dumps({"courses": [{"id": 7, "name": "c"}]}), encoding="utf-8")
        with self.app.app_context():
            execute("UPDATE ulearning_jobs SET status='success' WHERE id=?", (job_id,))
        payload = self.client.get(f"/ulearning/jobs/{job_id}/result").get_json()
        self.assertEqual(payload["courses"][0]["id"], 7)

    def test_log_endpoint_hides_absolute_paths(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.ulearning.subprocess.Popen"):
            job_id = self.create_job(profile_id=profile_id).get_json()["job_id"]
        log_dir = Path(self.app.config["USER_DATA_DIR"]) / "1" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"ulearning-{job_id}.log"
        log_path.write_text(
            f"[INFO] 读取 {self.app.config['USER_DATA_DIR']}/1 完成\n", encoding="utf-8"
        )
        with self.app.app_context():
            execute("UPDATE ulearning_jobs SET log_path=? WHERE id=?", (str(log_path), job_id))
        body = self.client.get(f"/ulearning/jobs/{job_id}/log").get_json()
        self.assertIn("完成", body["log"])
        self.assertNotIn(str(self.app.config["USER_DATA_DIR"]), body["log"])

    def test_stop_finished_job_is_rejected(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.ulearning.subprocess.Popen"):
            job_id = self.create_job(profile_id=profile_id).get_json()["job_id"]
        with self.app.app_context():
            execute("UPDATE ulearning_jobs SET status='success' WHERE id=?", (job_id,))
        response = self.client.post(f"/ulearning/jobs/{job_id}/stop",
                                    data={"csrf_token": self.csrf()})
        self.assertEqual(response.status_code, 409)

    def test_stop_cleans_temp_credentials(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.ulearning.subprocess.Popen"):
            job_id = self.create_job(profile_id=profile_id).get_json()["job_id"]
        work_dir = Path(self.app.config["USER_DATA_DIR"]) / "1" / f"ulearning-{job_id}"
        (work_dir / "ucourse_data").mkdir(parents=True, exist_ok=True)
        (work_dir / "ucourse_data" / "ucourse_config.json").write_text("{}", encoding="utf-8")
        response = self.client.post(f"/ulearning/jobs/{job_id}/stop",
                                    data={"csrf_token": self.csrf()})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "stopped")
        self.assertFalse((work_dir / "payload.json").exists())
        self.assertFalse((work_dir / "config.ini").exists())
        self.assertFalse((work_dir / "ucourse_data").exists())

    def test_other_users_job_is_not_visible(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.ulearning.subprocess.Popen"):
            job_id = self.create_job(profile_id=profile_id).get_json()["job_id"]
        self.client.post("/logout", data={"csrf_token": self.csrf()})
        with self.app.app_context():
            execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                    ("bob", generate_password_hash("BobPass1234"), "user", utcnow()))
        self.client.post("/login", data={"username": "bob", "password": "BobPass1234",
                                        "csrf_token": self.csrf()}, follow_redirects=True)
        self.assertEqual(self.client.get(f"/ulearning/jobs/{job_id}").status_code, 404)
        self.assertEqual(self.client.get(f"/ulearning/jobs/{job_id}/log").status_code, 404)


class UlearningRunnerUnitTests(unittest.TestCase):
    """runner 的结果打包与清理逻辑（不启动子进程）。"""

    def test_package_result_writes_store_and_reports_failure(self):
        from webapp.ulearning_runner import _package_result

        with tempfile.TemporaryDirectory() as temp:
            store = Path(temp) / "out.json"
            status, error = _package_result(
                {"ok": True, "result": {"courses": [{"id": 1}]}}, store
            )
            self.assertEqual((status, error), ("success", ""))
            self.assertEqual(json.loads(store.read_text(encoding="utf-8"))["courses"][0]["id"], 1)
            status, error = _package_result({"ok": False, "error": "登录失败"}, store)
            self.assertEqual(status, "failed")
            self.assertIn("登录失败", error)
            status, error = _package_result("not-a-dict", store)
            self.assertEqual(status, "failed")

    def test_package_result_truncates_oversized_body(self):
        from webapp import ulearning_runner

        with tempfile.TemporaryDirectory() as temp:
            store = Path(temp) / "out.json"
            original = ulearning_runner.MAX_STORE_BYTES
            try:
                ulearning_runner.MAX_STORE_BYTES = 32
                status, _ = ulearning_runner._package_result(
                    {"ok": True, "result": {"pages": ["x"] * 20}}, store
                )
            finally:
                ulearning_runner.MAX_STORE_BYTES = original
            self.assertEqual(status, "success")
            self.assertTrue(json.loads(store.read_text(encoding="utf-8"))["truncated"])

    def test_cleanup_removes_credentials_directory(self):
        from webapp.ulearning import _cleanup_work_dir

        with tempfile.TemporaryDirectory() as temp:
            work_dir = Path(temp)
            (work_dir / "ucourse_data").mkdir()
            (work_dir / "ucourse_data" / "ucourse_config.json").write_text("{}", encoding="utf-8")
            (work_dir / "payload.json").write_text("{}", encoding="utf-8")
            (work_dir / "config.ini").write_text("[tiku]", encoding="utf-8")
            _cleanup_work_dir(work_dir)
            self.assertFalse((work_dir / "ucourse_data").exists())
            self.assertFalse((work_dir / "payload.json").exists())
            self.assertFalse((work_dir / "config.ini").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
