# -*- coding: utf-8 -*-
"""作业自动答题 Web 页面与接口测试。

不启动真实子进程：统一 mock ``subprocess.Popen``，只验证「任务创建 → 状态轮询 →
结果渲染」这条 Web 侧链路，以及鉴权 / CSRF / 并发保护 / 参数白名单。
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
from webapp.config_service import DEFAULT_CONFIG, parse_form, save_config, validate_config  # noqa: E402
from webapp.db import execute, query_one, utcnow  # noqa: E402


class HomeworkWebTestCase(unittest.TestCase):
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
            config["tiku"].update({"provider": "TikuYanxi", "tokens": "demo"})
            config["homework"].update(overrides)
            save_config(user_id, config)
            return query_one(
                "SELECT id FROM config_profiles WHERE user_id=? ORDER BY id LIMIT 1", (user_id,)
            )["id"]

    def create_job(self, **fields):
        payload = {"csrf_token": self.csrf(), "action": "list"}
        payload.update(fields)
        return self.client.post("/homework/jobs", data=payload)

    # ---- 页面 ----
    def test_page_requires_login(self):
        response = self.client.get("/homework")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_page_renders_with_nav_entry(self):
        self.configure_profile()
        self.login()
        response = self.client.get("/homework")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("作业自动答题", body)
        self.assertIn("拉取作业列表", body)
        self.assertIn("homework.js", body)
        # 导航里出现「作业答题」入口
        self.assertIn("作业答题", body)

    # ---- CSRF / 参数校验 ----
    def test_create_job_requires_csrf(self):
        self.configure_profile()
        self.login()
        response = self.client.post("/homework/jobs", data={"action": "list"})
        self.assertEqual(response.status_code, 400)

    def test_create_job_rejects_unknown_action(self):
        profile_id = self.configure_profile()
        self.login()
        response = self.create_job(action="delete-all", profile_id=profile_id)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["ok"])

    def test_create_job_requires_valid_profile(self):
        self.configure_profile()
        self.login()
        response = self.create_job(profile_id="99999")
        self.assertEqual(response.status_code, 400)

    # ---- 任务创建 ----
    def test_create_list_job_spawns_runner(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.homework.subprocess.Popen") as popen:
            response = self.create_job(profile_id=profile_id)
        self.assertEqual(response.status_code, 202)
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        job_id = payload["job_id"]
        popen.assert_called_once()

        args = popen.call_args[0][0]
        self.assertIn("homework_runner.py", " ".join(args))
        self.assertIn("list", args)

        status = self.client.get(f"/homework/jobs/{job_id}").get_json()
        self.assertEqual(status["status"], "running")
        self.assertEqual(status["action"], "list")

    def test_answer_job_passes_work_ids_and_mode(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.homework.subprocess.Popen") as popen:
            response = self.client.post("/homework/jobs", data={
                "csrf_token": self.csrf(),
                "action": "answer",
                "profile_id": str(profile_id),
                "work_id": ["12345", "67890"],
                "mode": "save",
            })
        self.assertEqual(response.status_code, 202)
        args = popen.call_args[0][0]
        self.assertIn("12345", args)
        self.assertIn("67890", args)
        self.assertIn("--save-only", args)
        self.assertNotIn("--submit", args)

    def test_work_id_whitelist_blocks_injection(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.homework.subprocess.Popen") as popen:
            self.client.post("/homework/jobs", data={
                "csrf_token": self.csrf(),
                "action": "answer",
                "profile_id": str(profile_id),
                "work_id": ["123; rm -rf /", "--submit"],
            })
        args = popen.call_args[0][0]
        self.assertNotIn("123; rm -rf /", args)
        self.assertNotIn("--submit", args)

    def test_concurrent_job_is_rejected(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.homework.subprocess.Popen"):
            first = self.create_job(profile_id=profile_id)
            second = self.create_job(profile_id=profile_id)
        self.assertEqual(first.status_code, 202)
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.get_json()["job_id"], first.get_json()["job_id"])

    # ---- 结果与日志 ----
    def test_status_returns_result_payload(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.homework.subprocess.Popen"):
            job_id = self.create_job(profile_id=profile_id).get_json()["job_id"]

        result = {"ok": True, "action": "list", "items": [
            {"work_id": "1001", "title": "第一章作业", "undone": True, "status": "未交"}]}
        with self.app.app_context():
            execute("UPDATE homework_jobs SET status='success', result=?, finished_at=? WHERE id=?",
                    (json.dumps(result, ensure_ascii=False), utcnow(), job_id))

        status = self.client.get(f"/homework/jobs/{job_id}").get_json()
        self.assertEqual(status["status"], "success")
        self.assertEqual(status["result"]["items"][0]["work_id"], "1001")

    def test_log_tail_is_returned(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.homework.subprocess.Popen"):
            job_id = self.create_job(profile_id=profile_id).get_json()["job_id"]

        with self.app.app_context():
            row = query_one("SELECT log_path FROM homework_jobs WHERE id=?", (job_id,))
        log_path = Path(row["log_path"])
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("\x1b[32m第一行\x1b[0m\n第二行日志\n", encoding="utf-8")

        payload = self.client.get(f"/homework/jobs/{job_id}/log").get_json()
        self.assertIn("第二行日志", payload["log"])
        # loguru 的 ANSI 颜色码必须被剥掉，否则页面显示成 [32m…[0m
        self.assertNotIn("\x1b[", payload["log"])
        self.assertIn("第一行", payload["log"])

    def test_runner_writes_utc_timestamps(self):
        """runner 落库时间必须是 UTC（与 webapp.db.utcnow 一致），否则页面出现 +00:00 / +08:00 混排。"""
        from webapp.homework_runner import now

        stamp = now()
        self.assertTrue(stamp.endswith("+00:00"), stamp)

    def test_stop_marks_job_stopped(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.homework.subprocess.Popen"):
            job_id = self.create_job(profile_id=profile_id).get_json()["job_id"]
        response = self.client.post(f"/homework/jobs/{job_id}/stop",
                                    data={"csrf_token": self.csrf()})
        self.assertTrue(response.get_json()["ok"])
        with self.app.app_context():
            self.assertEqual(
                query_one("SELECT status FROM homework_jobs WHERE id=?", (job_id,))["status"],
                "stopped",
            )

    def test_other_users_job_is_not_accessible(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.homework.subprocess.Popen"):
            job_id = self.create_job(profile_id=profile_id).get_json()["job_id"]

        self.client.post("/logout", data={"csrf_token": self.csrf()})
        with self.app.app_context():
            execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                    ("bob", generate_password_hash("BobPass1234"), "user", utcnow()))
        self.client.get("/login")
        with self.client.session_transaction() as session:
            token = session["csrf_token"]
        self.client.post("/login", data={"username": "bob", "password": "BobPass1234",
                                        "csrf_token": token})
        self.assertEqual(self.client.get(f"/homework/jobs/{job_id}").status_code, 404)

    def test_launch_failure_marks_job_failed(self):
        profile_id = self.configure_profile()
        self.login()
        with patch("webapp.homework.subprocess.Popen", side_effect=OSError("no python")):
            response = self.create_job(profile_id=profile_id)
        self.assertEqual(response.status_code, 500)
        job_id = response.get_json()["job_id"]
        with self.app.app_context():
            self.assertEqual(
                query_one("SELECT status FROM homework_jobs WHERE id=?", (job_id,))["status"],
                "failed",
            )

    # ---- 总开关 ----
    def test_disabled_answer_is_refused_but_list_allowed(self):
        profile_id = self.configure_profile(enabled=False)
        self.login()

        response = self.client.post("/homework/jobs", data={
            "csrf_token": self.csrf(),
            "action": "answer",
            "profile_id": str(profile_id),
            "work_id": "1001",
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("暂停", response.get_json()["error"])

        with patch("webapp.homework.subprocess.Popen"):
            listing = self.create_job(profile_id=profile_id)
        self.assertEqual(listing.status_code, 202)

    def test_page_shows_paused_banner_when_disabled(self):
        self.configure_profile(enabled=False)
        self.login()
        body = self.client.get("/homework").get_data(as_text=True)
        self.assertIn("作业答题已暂停", body)
        self.assertIn('data-enabled="0"', body)

    def test_page_marks_enabled(self):
        self.configure_profile()
        self.login()
        body = self.client.get("/homework").get_data(as_text=True)
        self.assertIn('data-enabled="1"', body)


class HomeworkConfigTestCase(unittest.TestCase):
    def test_parse_form_reads_homework_fields(self):
        config = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
        config["common"].update({"username": "13800000000", "password": "demo"})
        parsed = parse_form({
            "homework.submit": "on",
            "homework.enabled": "on",
            "homework.only_undone": "on",
            # 未勾选的复选框浏览器根本不会提交，故这里直接省略 random_fill
            "homework.cover_rate": "0.75",
            "homework.max_works": "5",
            "homework.delay": "0.5",
        }, config)
        self.assertIs(parsed["homework"]["submit"], True)
        self.assertIs(parsed["homework"]["enabled"], True)
        self.assertIs(parsed["homework"]["random_fill"], False)
        self.assertAlmostEqual(parsed["homework"]["cover_rate"], 0.75)
        self.assertEqual(parsed["homework"]["max_works"], 5)
        self.assertAlmostEqual(parsed["homework"]["delay"], 0.5)

    def test_validate_config_rejects_bad_ranges(self):
        config = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
        config["common"].update({"username": "13800000000", "password": "demo"})
        config["homework"]["cover_rate"] = 1.5
        with self.assertRaises(ValueError):
            validate_config(config)

        config["homework"]["cover_rate"] = 0.9
        config["homework"]["max_works"] = 0
        with self.assertRaises(ValueError):
            validate_config(config)

    def test_write_ini_roundtrip_contains_homework(self):
        config = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
        config["common"].update({"username": "13800000000", "password": "demo"})
        config["homework"]["submit"] = True
        with tempfile.TemporaryDirectory() as temp:
            from webapp.config_service import write_ini

            target = Path(temp) / "config.ini"
            write_ini(config, target)
            text = target.read_text(encoding="utf-8")
        self.assertIn("[homework]", text)
        self.assertIn("submit = true", text)


class HomeworkConcurrencyAndStateTests(unittest.TestCase):
    """并发唯一索引、终态守卫、僵尸回收、启动失败清理。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.user_dir = root / "users"
        self.app = create_app({
            "TESTING": True, "SECRET_KEY": "s", 
            "DATA_ENCRYPTION_KEY": Fernet.generate_key().decode(),
            "DATABASE": str(root / "test.db"), "USER_DATA_DIR": str(self.user_dir),
        })
        with self.app.app_context():
            execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                    ("alice", generate_password_hash("AlicePass123"), "user", utcnow()))
        self.client = self.app.test_client()
        self.client.get("/login")
        with self.client.session_transaction() as session:
            token = session["csrf_token"]
        self.client.post("/login", data={"username": "alice", "password": "AlicePass123",
                                        "csrf_token": token})
        with self.app.app_context():
            from webapp.homework import ensure_schema

            ensure_schema()
            uid = query_one("SELECT id FROM users WHERE username='alice'")["id"]
            cfg = {k: dict(v) for k, v in DEFAULT_CONFIG.items()}
            cfg["common"].update({"username": "13800000000", "password": "x"})
            save_config(uid, cfg)
            self.uid = uid
            self.pid = query_one("SELECT id FROM config_profiles WHERE user_id=?",
                                 (uid,))["id"]

    def tearDown(self):
        self.temp.cleanup()

    def _csrf(self):
        self.client.get("/login")
        with self.client.session_transaction() as session:
            return session["csrf_token"]

    def _create(self, **extra):
        data = {"csrf_token": self._csrf(), "action": "list", "profile_id": str(self.pid)}
        data.update(extra)
        return self.client.post("/homework/jobs", data=data)

    def test_duplicate_active_rows_are_rejected_by_unique_index(self):
        import sqlite3

        with self.app.app_context():
            execute("INSERT INTO homework_jobs(user_id,action,status,created_at)"
                    " VALUES(?,?,?,?)", (self.uid, "list", "running", utcnow()))
            with self.assertRaises(sqlite3.IntegrityError):
                execute("INSERT INTO homework_jobs(user_id,action,status,created_at)"
                        " VALUES(?,?,?,?)", (self.uid, "list", "running", utcnow()))

    def test_terminal_status_is_not_regressed_to_running(self):
        with patch("webapp.homework.subprocess.Popen") as popen:
            response = self._create()
        job_id = response.get_json()["job_id"]
        # 模拟 runner 抢先写回终态
        with self.app.app_context():
            execute("UPDATE homework_jobs SET status='success' WHERE id=?", (job_id,))
            cursor = execute(
                "UPDATE homework_jobs SET status='running', pid=? WHERE id=? AND status='queued'",
                (None, job_id),
            )
            self.assertEqual(cursor.rowcount, 0)
            self.assertEqual(
                query_one("SELECT status FROM homework_jobs WHERE id=?", (job_id,))["status"],
                "success",
            )

    def test_stale_running_job_is_reaped(self):
        with patch("webapp.homework.subprocess.Popen"):
            first = self._create()
        job_id = first.get_json()["job_id"]
        work_dir = Path(self.user_dir) / str(self.uid) / f"homework-{job_id}"
        self.assertTrue((work_dir / "config.ini").exists())
        with self.app.app_context():
            execute("UPDATE homework_jobs SET status='running', pid=NULL, created_at=?"
                    " WHERE id=?", ("2020-01-01T00:00:00+00:00", job_id))
        # 打开页面即触发回收；随后可以重新创建
        self.assertEqual(self.client.get("/homework").status_code, 200)
        with self.app.app_context():
            self.assertEqual(
                query_one("SELECT status FROM homework_jobs WHERE id=?", (job_id,))["status"],
                "failed",
            )
        # 回收同时要清掉明文凭据（runner 的 finally 在硬杀/重启时跑不到）
        self.assertFalse((work_dir / "config.ini").exists())
        self.assertFalse((work_dir / "cookies.txt").exists())
        with patch("webapp.homework.subprocess.Popen"):
            again = self._create()
        self.assertEqual(again.status_code, 202)

    def test_launch_failure_removes_plaintext_credentials(self):
        with patch("webapp.homework.subprocess.Popen", side_effect=OSError("no python")):
            response = self._create()
        self.assertEqual(response.status_code, 500)
        job_id = response.get_json()["job_id"]
        work_dir = Path(self.user_dir) / str(self.uid) / f"homework-{job_id}"
        self.assertFalse((work_dir / "config.ini").exists())
        self.assertFalse((work_dir / "cookies.txt").exists())
        with self.app.app_context():
            self.assertEqual(
                query_one("SELECT status FROM homework_jobs WHERE id=?", (job_id,))["status"],
                "failed",
            )

    def test_large_result_stays_valid_json(self):
        from webapp.homework_runner import _summarize

        payload = json.dumps({"ok": True, "action": "list",
                              "items": [{"work_id": str(i), "title": "x" * 500}
                                        for i in range(3000)]})
        summary = _summarize(payload)
        parsed = json.loads(summary)          # 必须是合法 JSON
        self.assertTrue(parsed["ok"])
        self.assertEqual(len(parsed["items"]), 200)
        self.assertTrue(parsed["truncated"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
