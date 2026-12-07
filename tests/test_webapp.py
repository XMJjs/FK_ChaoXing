import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
from bs4 import BeautifulSoup
from werkzeug.security import generate_password_hash

from webapp import create_app
from webapp.config_service import DEFAULT_CONFIG, load_config, save_config, write_ini, parse_form
from webapp.db import execute, query_one, utcnow
from api.timeutil import BEIJING
from api.ai_setup import effective_answer_config
from api import project_info
from api.updates import ReleaseAsset


class WebAppTestCase(unittest.TestCase):
    def test_force_video_time_can_be_enabled_and_disabled_and_exported(self):
        config = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
        config["common"].update({"username": "student", "password": "test"})
        enabled = parse_form({"common.force_video_time": "on"}, config)
        self.assertIs(enabled["common"]["force_video_time"], True)
        disabled = parse_form({}, enabled)
        self.assertIs(disabled["common"]["force_video_time"], False)
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "config.ini"
            write_ini(enabled, output)
            self.assertIn("force_video_time = true", output.read_text(encoding="utf-8"))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.app = create_app({"TESTING": True, "SECRET_KEY": "test-secret", "DATA_ENCRYPTION_KEY": Fernet.generate_key().decode(),
                               "DATABASE": str(root / "test.db"), "USER_DATA_DIR": str(root / "users")})
        with self.app.app_context():
            execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                    ("admin", generate_password_hash("AdminPass123"), "admin", utcnow()))
            execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                    ("alice", generate_password_hash("AlicePass123"), "user", utcnow()))
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp.cleanup()

    def csrf(self):
        self.client.get("/login")
        with self.client.session_transaction() as session:
            return session["csrf_token"]

    def login(self, username, password):
        return self.client.post("/login", data={"username": username, "password": password, "csrf_token": self.csrf()}, follow_redirects=True)

    def configure_profile(self, schedule_windows=None):
        with self.app.app_context():
            user_id = query_one("SELECT id FROM users WHERE username='alice'")["id"]
            config = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
            config["common"].update({"username": "13800000000", "password": "AlicePass123"})
            save_config(user_id, config)
            profile_id = query_one(
                "SELECT id FROM config_profiles WHERE user_id=? AND is_active=1", (user_id,)
            )["id"]
            if schedule_windows is not None:
                execute(
                    "INSERT INTO task_schedules(user_id,profile_id,windows,enabled,updated_at) "
                    "VALUES(?,?,?,?,?)",
                    (user_id, profile_id, schedule_windows, int(bool(schedule_windows)), utcnow()),
                )
        return user_id, profile_id

    def test_login_and_admin_authorization(self):
        response = self.login("alice", "AlicePass123")
        self.assertEqual(response.status_code, 200)
        self.assertIn("任务总览".encode(), response.data)
        self.assertEqual(self.client.get("/admin/").status_code, 403)

    def test_install_update_rejects_unauthorized_and_busy_requests(self):
        self.app.config.update(MANAGED_UPDATES=True, PROJECT_ROOT=self.temp.name)
        endpoint = "/about/updates/install"
        self.login("alice", "AlicePass123")
        self.assertEqual(self.client.post(endpoint, data={"csrf_token": self.csrf()}).status_code, 403)
        self.client.post("/logout", data={"csrf_token": self.csrf()})
        self.login("admin", "AdminPass123")
        self.assertEqual(self.client.post(endpoint).status_code, 400)
        with self.app.app_context():
            admin_id = query_one("SELECT id FROM users WHERE role='admin'")["id"]
            execute("INSERT INTO tasks(user_id,status,log_path,created_at) VALUES(?,'running',?,?)",
                    (admin_id, "fixture.log", utcnow()))
        asset = ReleaseAsset("v" + project_info.VERSION, project_info.BUILD_NUMBER + 1, "update.zip", 1, "0" * 64)
        with patch("webapp.dashboard._web_update", return_value=asset):
            response = self.client.post(endpoint, data={"csrf_token": self.csrf(), "tag": asset.tag, "build": asset.build})
        self.assertEqual(response.status_code, 409)
        self.assertFalse((Path(self.temp.name) / ".web-update").exists())

    def test_about_lists_version_attribution_and_usage_notices(self):
        public = self.client.get("/about")
        self.assertEqual(public.status_code, 200)
        for value in (project_info.VERSION, project_info.MAINTAINER, project_info.UPSTREAM,
                      "使用须知与免责说明", "由使用者自行承担"):
            self.assertIn(value, public.get_data(as_text=True))
        self.login("alice", "AlicePass123")
        about = BeautifulSoup(self.client.get("/about").data, "html.parser")
        self.assertEqual(len(about.select("main h1")), 1)
        self.assertEqual(about.select_one("a[aria-current=page]")["href"], "/about")

    def test_answer_modes_keep_legacy_chain_and_do_not_expose_keys(self):
        self.login("alice", "AlicePass123")
        with self.app.app_context():
            user_id = query_one("SELECT id FROM users WHERE username='alice'")["id"]
            config = load_config(user_id)
            config["tiku"].update(provider="AI, TikuYanxi", key="private-fixture-key",
                                  deepseek_key="other-private-key")
            save_config(user_id, config)
        html = self.client.get("/settings").data
        soup = BeautifulSoup(html, "html.parser")
        select = soup.select_one('select[name="tiku.service_mode"]')
        self.assertEqual([option.text for option in select.find_all("option")], ["题库", "DeepSeek", "其他 AI 接入"])
        self.assertEqual(select.select_one("[selected]")["value"], "custom")
        self.assertEqual(soup.select_one('[name="tiku_custom_provider"] [selected]')["value"], "AI, TikuYanxi")
        self.assertIn("hidden", soup.select_one('[data-answer-mode="deepseek"]').attrs)
        self.assertIn(b"deepseek-flash", html)
        self.assertIn(b"https://platform.deepseek.com/top_up", html)
        self.assertNotIn(b"private-fixture-key", html)
        self.assertNotIn(b"other-private-key", html)

    def test_deepseek_form_ignores_other_credentials_and_restores_legacy_chain(self):
        config = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
        config["common"].update(username="student", password="password")
        config["tiku"].update(provider="TikuYanxi, AI", key="custom-fixture", model="custom",
                              endpoint="https://gateway.example.test/v1", http_proxy="http://proxy.example.test")
        with self.assertRaisesRegex(ValueError, "DeepSeek API Key"):
            parse_form({"tiku.service_mode": "deepseek", "tiku.key": "wrong-key"}, config)
        deepseek = parse_form({"tiku.service_mode": "deepseek", "tiku.deepseek_key": "official-fixture",
                               "tiku.endpoint": "https://other.example.test", "tiku.model": "spoof",
                               "tiku.key": "wrong-key", "tiku.http_proxy": "http://other.example.test"}, config)
        runtime = effective_answer_config(deepseek["tiku"])
        self.assertEqual((runtime["provider"], runtime["key"], runtime["ai_vision"]), ("AI", "official-fixture", "true"))
        self.assertEqual((runtime["endpoint"], runtime["model"], runtime["http_proxy"]),
                         ("https://api.deepseek.com", "deepseek-flash", ""))
        legacy = parse_form({"tiku.service_mode": "custom", "tiku_custom_provider": "TikuYanxi, AI",
                             "tiku.deepseek_key": "must-not-change"}, deepseek)["tiku"]
        self.assertEqual(legacy["service_mode"], "")
        self.assertEqual(legacy["deepseek_key"], "official-fixture")
        self.assertEqual(legacy["provider"], "TikuYanxi, AI")
        self.assertEqual(legacy["key"], "custom-fixture")
        with self.assertRaises(ValueError):
            parse_form({"tiku.service_mode": "bank", "tiku_bank_provider": "AI"}, deepseek)

    def test_admin_can_create_user_and_password_is_hashed(self):
        self.login("admin", "AdminPass123")
        with self.client.session_transaction() as session:
            csrf = session["csrf_token"]
        response = self.client.post("/admin/users", data={"csrf_token": csrf, "username": "bob", "password": "BobPassword123", "role": "user"})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            user = query_one("SELECT * FROM users WHERE username='bob'")
            self.assertIsNotNone(user)
            self.assertNotIn("BobPassword123", user["password_hash"])
            self.assertEqual(user["must_change_password"], 1)

    def test_user_cannot_read_another_users_task(self):
        with self.app.app_context():
            admin_id = query_one("SELECT id FROM users WHERE username='admin'")["id"]
            cursor = execute("INSERT INTO tasks(user_id,status,log_path,created_at) VALUES(?,?,?,?)", (admin_id, "success", "/tmp/nope", utcnow()))
            task_id = cursor.lastrowid
        self.login("alice", "AlicePass123")
        self.assertEqual(self.client.get(f"/tasks/{task_id}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/tasks/{task_id}").status_code, 404)

    def test_sensitive_config_is_encrypted(self):
        with self.app.app_context():
            user_id = query_one("SELECT id FROM users WHERE username='alice'")["id"]
            config = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
            config["common"].update({"username": "13800000000", "password": "PlatformSecret", "course_list": "123"})
            save_config(user_id, config)
            raw = query_one("SELECT encrypted_config FROM user_configs WHERE user_id=?", (user_id,))["encrypted_config"]
            self.assertNotIn(b"PlatformSecret", raw)
            self.assertEqual(load_config(user_id)["common"]["password"], "PlatformSecret")

    def test_login_csrf_expiry_refreshes_login_page(self):
        self.client.get("/login")
        response = self.client.post("/login", data={"username": "admin", "password": "AdminPass123"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/login")

    def test_business_csrf_is_still_required(self):
        self.login("admin", "AdminPass123")
        self.assertEqual(self.client.post("/logout").status_code, 400)

    def test_health_endpoint(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "ok")

    def test_course_discovery_requires_login(self):
        self.assertEqual(self.client.get("/api/courses").status_code, 302)

    def test_course_discovery_uses_current_form_and_returns_courses(self):
        self.login("alice", "AlicePass123")
        with self.client.session_transaction() as session:
            csrf = session["csrf_token"]
        courses = [{"course_id": "123", "clazz_id": "456", "cpi": "789", "title": "数据结构", "teacher": "老师", "desc": ""}]
        with patch("webapp.course_service.fetch_courses", return_value=courses) as mocked:
            response = self.client.post("/api/courses", data={
                "csrf_token": csrf,
                "common.username": "13800000000",
                "common.password": "AlicePass123",
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["courses"], courses)
        self.assertEqual(mocked.call_count, 1)

    def test_admin_can_filter_users_and_keep_tasks_tab(self):
        self.login("admin", "AdminPass123")
        with self.client.session_transaction() as session:
            csrf = session["csrf_token"]
        response = self.client.get("/admin/?tab=users&user_q=alice")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<strong>alice</strong>", response.data)
        self.assertNotIn(b"<td><strong>admin</strong>", response.data)
        response = self.client.get("/admin/?tab=tasks&task_status=failed")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"name=\"task_status\"", response.data)

    def test_invitation_registration_is_single_use(self):
        self.login("admin", "AdminPass123")
        with self.client.session_transaction() as session:
            csrf = session["csrf_token"]
        response = self.client.post("/admin/invitations", data={"csrf_token": csrf, "max_uses": "1", "valid_days": "7"}, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        import re
        match = re.search(r"邀请码（仅显示一次）：([A-Za-z0-9_-]+)", response.get_data(as_text=True))
        self.assertIsNotNone(match)
        code = match.group(1)
        self.client.post("/logout", data={"csrf_token": csrf})
        response = self.client.get("/register")
        with self.client.session_transaction() as session:
            register_csrf = session["csrf_token"]
        response = self.client.post("/register", data={"csrf_token": register_csrf, "username": "newuser", "password": "NewUserPass123", "invite_code": code})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertIsNotNone(query_one("SELECT id FROM users WHERE username='newuser'"))
        self.client.get("/register")
        with self.client.session_transaction() as session:
            register_csrf = session["csrf_token"]
        response = self.client.post("/register", data={"csrf_token": register_csrf, "username": "seconduser", "password": "SecondPass123", "invite_code": code})
        self.assertEqual(response.status_code, 200)
        self.assertIn("邀请码无效或已失效".encode(), response.data)

    def test_health_endpoint_has_no_login_requirement(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["service"], "chaoxing-webui")

    def test_profile_limit_uses_admin_quota(self):
        self.login("admin", "AdminPass123")
        with self.app.app_context():
            user_id = query_one("SELECT id FROM users WHERE username='alice'")["id"]
            execute("UPDATE users SET max_profiles=3 WHERE id=?", (user_id,))
        self.client.post("/logout", data={"csrf_token": self.csrf()})
        self.login("alice", "AlicePass123")
        for index in range(2):
            response = self.client.post("/settings", data={"csrf_token": self.csrf(), "action": "create", "profile_name": f"账号{index}"})
            self.assertEqual(response.status_code, 302)
        response = self.client.post("/settings", data={"csrf_token": self.csrf(), "action": "create", "profile_name": "第四份"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("管理员设置的配置档案上限".encode(), response.data)

    def test_active_task_limit_is_five(self):
        self.login("alice", "AlicePass123")
        with self.app.app_context():
            user_id = query_one("SELECT id FROM users WHERE username='alice'")["id"]
            from webapp.config_service import save_config
            config = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
            config["common"].update({"username": "13800000000", "password": "AlicePass123"})
            save_config(user_id, config)
            for index in range(5):
                execute("INSERT INTO tasks(user_id,status,log_path,created_at) VALUES(?,?,?,?)", (user_id, "queued", f"/tmp/{index}", utcnow()))
        response = self.client.post("/tasks", data={"csrf_token": self.csrf()})
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as session:
            self.assertIn("最多同时运行 1 个活动任务", session.get("_flashes", []).__str__())

    def test_same_profile_cannot_start_concurrently_even_with_higher_user_quota(self):
        self.login("alice", "AlicePass123")
        user_id, profile_id = self.configure_profile()
        with self.app.app_context():
            execute("UPDATE users SET max_active_tasks=2 WHERE id=?", (user_id,))
            execute(
                "INSERT INTO tasks(user_id,status,profile_id,log_path,created_at) VALUES(?,?,?,?,?)",
                (user_id, "running", profile_id, "/tmp/active-profile.log", utcnow()),
            )
        response = self.client.post(
            "/tasks",
            data={"csrf_token": self.csrf(), "profile_id": str(profile_id)},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("已有活动任务".encode(), response.data)
        with self.app.app_context():
            count = query_one("SELECT COUNT(*) AS count FROM tasks WHERE profile_id=?", (profile_id,))["count"]
        self.assertEqual(count, 1)

    def test_database_prevents_duplicate_active_tasks_for_same_profile(self):
        with self.app.app_context():
            user_id, profile_id = self.configure_profile()
            execute(
                "INSERT INTO tasks(user_id,status,profile_id,log_path,created_at) VALUES(?,?,?,?,?)",
                (user_id, "running", profile_id, "/tmp/first.log", utcnow()),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                execute(
                    "INSERT INTO tasks(user_id,status,profile_id,log_path,created_at) VALUES(?,?,?,?,?)",
                    (user_id, "queued", profile_id, "/tmp/second.log", utcnow()),
                )

    def test_profile_schedule_is_saved_from_settings(self):
        self.login("alice", "AlicePass123")
        self.client.get("/settings")
        with self.app.app_context():
            user_id = query_one("SELECT id FROM users WHERE username='alice'")["id"]
            profile_id = query_one(
                "SELECT id FROM config_profiles WHERE user_id=? AND is_active=1", (user_id,)
            )["id"]
        response = self.client.post("/settings", data={
            "csrf_token": self.csrf(),
            "action": "schedule",
            "profile_id": str(profile_id),
            "schedule_windows": "14:00-15:00\n17:00-17:30",
        })
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            schedule = query_one(
                "SELECT windows,enabled FROM task_schedules WHERE user_id=? AND profile_id=?",
                (user_id, profile_id),
            )
            self.assertEqual(schedule["windows"], '[["14:00", "15:00"], ["17:00", "17:30"]]')
            self.assertEqual(schedule["enabled"], 1)

    def test_schedule_configuration_alone_never_starts_task(self):
        self.login("alice", "AlicePass123")
        user_id, profile_id = self.configure_profile('[["14:00", "15:00"]]')
        from webapp.scheduler import run_due_schedules
        with patch("webapp.scheduler._start_scheduled_task", return_value=None) as start:
            with self.app.app_context():
                self.assertEqual(run_due_schedules(self.app, datetime(2026, 11, 4, 14, 30)), [])
                start.assert_not_called()
                self.assertEqual(
                    query_one("SELECT COUNT(*) AS count FROM tasks WHERE user_id=?", (user_id,))["count"],
                    0,
                )
                self.assertEqual(query_one("SELECT COUNT(*) AS count FROM schedule_runs")["count"], 0)

    def test_manual_request_uses_beijing_time_for_utc_clock(self):
        self.login("alice", "AlicePass123")
        user_id, profile_id = self.configure_profile('[["14:00", "15:00"]]')
        fixed = datetime(2026, 11, 4, 13, 0, tzinfo=BEIJING)
        with patch("webapp.dashboard.beijing_now", return_value=fixed):
            self.client.post(
                "/tasks",
                data={"csrf_token": self.csrf(), "profile_id": str(profile_id)},
            )
        with self.app.app_context():
            request_id = query_one("SELECT id FROM schedule_runs WHERE task_id IS NULL")["id"]
        from webapp.scheduler import run_due_schedules
        with patch("webapp.scheduler._start_scheduled_task", return_value=77) as start:
            with self.app.app_context():
                self.assertEqual(
                    run_due_schedules(self.app, datetime(2026, 11, 4, 6, 30, tzinfo=timezone.utc)),
                    [77],
                )
            start.assert_called_once_with(user_id, profile_id, request_id,
                                          datetime(2026, 11, 4, 6, 30, tzinfo=timezone.utc))

    def test_dashboard_renders_utc_timestamp_as_beijing_time(self):
        self.login("alice", "AlicePass123")
        with self.app.app_context():
            user_id = query_one("SELECT id FROM users WHERE username='alice'")["id"]
            execute(
                "INSERT INTO tasks(user_id,status,log_path,created_at) VALUES(?,?,?,?)",
                (user_id, "queued", "/tmp/timezone-fixture.log",
                 "2026-11-30T00:30:00+00:00"),
            )
        response = self.client.get("/")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("2026-11-30 08:30:00", html)
        self.assertNotIn("2026-11-30T00:30:00+00:00", html)

    def test_failed_window_start_can_retry_before_window_ends(self):
        self.login("alice", "AlicePass123")
        user_id, profile_id = self.configure_profile('[["14:00", "15:00"]]')
        with self.app.app_context():
            schedule_id = query_one("SELECT id FROM task_schedules WHERE profile_id=?", (profile_id,))["id"]
            execute(
                "INSERT INTO schedule_runs(schedule_id,run_date,window_index,created_at,queue_state) VALUES(?,?,?,?,'waiting')",
                (schedule_id, "2026-11-04", 0, utcnow()),
            )
        from webapp.scheduler import run_due_schedules
        with patch("webapp.scheduler._start_scheduled_task", side_effect=[RuntimeError("spawn failed"), 78]):
            with self.app.app_context():
                now = datetime(2026, 11, 4, 14, 30)
                self.assertEqual(run_due_schedules(self.app, now), [])
                self.assertEqual(run_due_schedules(self.app, now), [78])

    def test_scheduled_start_waits_for_same_profile_to_finish(self):
        self.login("alice", "AlicePass123")
        user_id, profile_id = self.configure_profile('[["14:00", "15:00"]]')
        with self.app.app_context():
            schedule_id = query_one("SELECT id FROM task_schedules WHERE profile_id=?", (profile_id,))["id"]
            execute(
                "INSERT INTO schedule_runs(schedule_id,run_date,window_index,created_at,queue_state) VALUES(?,?,?,?,'waiting')",
                (schedule_id, "2026-11-04", 0, utcnow()),
            )
            request_id = query_one("SELECT id FROM schedule_runs WHERE task_id IS NULL")["id"]
            active_task = execute(
                "INSERT INTO tasks(user_id,status,profile_id,log_path,created_at) VALUES(?,?,?,?,?)",
                (user_id, "running", profile_id, "/tmp/manual.log", utcnow()),
            )
        from webapp.scheduler import run_due_schedules
        with patch("webapp.scheduler.subprocess.Popen", return_value=Mock(pid=43212)) as start, \
             patch.object(Path, "symlink_to"), patch("webapp.homework._group_alive", return_value=True):
            with self.app.app_context():
                now = datetime(2026, 11, 4, 14, 30, tzinfo=BEIJING)
                self.assertEqual(run_due_schedules(self.app, now), [])
                start.assert_not_called()
                execute("UPDATE tasks SET status='success' WHERE id=?", (active_task.lastrowid,))
                task_id, = run_due_schedules(self.app, now)
                self.assertEqual(run_due_schedules(self.app, now), [])
                row = query_one("SELECT task_id,queue_state,run_date FROM schedule_runs WHERE id=?", (request_id,))
                self.assertEqual(tuple(row), (None, "waiting", "2026-11-05"))
                self.assertIsNotNone(query_one("SELECT id FROM schedule_runs WHERE task_id=?", (task_id,)))
                execute("DELETE FROM tasks WHERE id=?", (task_id,))
                self.assertEqual(run_due_schedules(self.app, now), [])
                start.assert_called_once()

    def test_manual_start_outside_schedule_reserves_next_window(self):
        self.login("alice", "AlicePass123")
        user_id, profile_id = self.configure_profile('[["14:00", "15:00"]]')
        fixed = datetime(2026, 11, 4, 13, 0, tzinfo=BEIJING)
        with patch("webapp.dashboard.beijing_now", return_value=fixed), \
             patch("webapp.dashboard.subprocess.Popen") as popen:
            response = self.client.post(
                "/tasks",
                data={"csrf_token": self.csrf(), "profile_id": str(profile_id)},
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("已加入任务队列".encode(), response.data)
        popen.assert_not_called()
        with self.app.app_context():
            self.assertEqual(
                query_one("SELECT COUNT(*) AS count FROM tasks WHERE user_id=?", (user_id,))["count"],
                0,
            )
            reservation = query_one(
                "SELECT run_date,window_index,task_id FROM schedule_runs"
            )
            self.assertEqual(reservation["run_date"], "2026-11-04")
            self.assertEqual(reservation["window_index"], 0)
            self.assertIsNone(reservation["task_id"])

    def test_repeated_manual_start_does_not_duplicate_waiting_request(self):
        self.login("alice", "AlicePass123")
        user_id, profile_id = self.configure_profile('[["14:00", "15:00"]]')
        fixed = datetime(2026, 11, 4, 13, 0, tzinfo=BEIJING)
        with patch("webapp.dashboard.beijing_now", return_value=fixed):
            self.client.post(
                "/tasks",
                data={"csrf_token": self.csrf(), "profile_id": str(profile_id)},
            )
            response = self.client.post(
                "/tasks",
                data={"csrf_token": self.csrf(), "profile_id": str(profile_id)},
                follow_redirects=True,
            )
        self.assertIn("已在任务队列中".encode(), response.data)
        with self.app.app_context():
            self.assertEqual(query_one("SELECT COUNT(*) AS count FROM schedule_runs")["count"], 1)
            self.assertEqual(
                query_one("SELECT COUNT(*) AS count FROM tasks WHERE user_id=?", (user_id,))["count"],
                0,
            )

    def test_editing_schedule_keeps_pending_request_and_clearing_pauses_it(self):
        self.login("alice", "AlicePass123")
        user_id, profile_id = self.configure_profile('[["14:00", "15:00"]]')
        fixed = datetime(2026, 11, 4, 13, 0, tzinfo=BEIJING)
        form = {"csrf_token": self.csrf(), "action": "schedule", "profile_id": profile_id}
        with patch("webapp.dashboard.beijing_now", return_value=fixed):
            self.client.post(
                "/tasks",
                data={"csrf_token": self.csrf(), "profile_id": str(profile_id)},
            )
            with self.app.app_context():
                request_id = query_one("SELECT id FROM schedule_runs WHERE queue_state='waiting'")["id"]
            response = self.client.post("/settings", data={**form, "schedule_windows": "17:00-17:30"})
            self.assertEqual(response.status_code, 302)
            self.assertIn("17:00 至 17:30".encode(), self.client.get("/queue").data)
            response = self.client.post("/settings", data={**form, "schedule_windows": ""})
            self.assertEqual(response.status_code, 302)
        self.assertIn("未设置运行时段".encode(), self.client.get("/queue").data)
        with self.app.app_context():
            pending = query_one("SELECT id,queue_state FROM schedule_runs")
            self.assertEqual(tuple(pending), (request_id, "paused"))
            self.assertEqual(
                query_one("SELECT COUNT(*) AS count FROM tasks WHERE user_id=?", (user_id,))["count"],
                0,
            )

    def enqueue_for_alice(self, windows='[["14:00", "15:00"], ["17:00", "17:30"]]'):
        self.login("alice", "AlicePass123")
        _, profile_id = self.configure_profile(windows)
        with patch("webapp.dashboard.beijing_now", return_value=datetime(2026, 11, 4, 13, 0, tzinfo=BEIJING)):
            self.client.post("/tasks", data={"csrf_token": self.csrf(), "profile_id": profile_id})
        with self.app.app_context():
            return query_one("SELECT id FROM schedule_runs WHERE queue_state='waiting'")["id"]

    def test_queue_keeps_same_entry_across_dates_and_successful_starts_until_removed(self):
        from webapp.scheduler import run_due_schedules

        entry_id = self.enqueue_for_alice()
        with self.app.app_context(), patch("webapp.scheduler.subprocess.Popen", return_value=Mock(pid=43212)) as spawn, \
             patch.object(Path, "symlink_to"):
            user_id = query_one("SELECT id FROM users WHERE username='alice'")["id"]
            blocker = execute("INSERT INTO tasks(user_id,status,log_path,created_at) VALUES(?,'running','',?)",
                              (user_id, utcnow())).lastrowid
            for clock, expected in (
                ("2026-11-04T14:30", ("2026-11-04", 0)),
                ("2026-11-04T15:00", ("2026-11-04", 1)),
                ("2026-11-04T17:30", ("2026-11-05", 0)),
            ):
                self.assertEqual(run_due_schedules(self.app, datetime.fromisoformat(clock + "+08:00")), [])
                row = query_one("SELECT run_date,window_index FROM schedule_runs WHERE id=? AND queue_state='waiting'",
                                (entry_id,))
                self.assertEqual(tuple(row), expected)
            spawn.assert_not_called()
            execute("UPDATE tasks SET status='success' WHERE id=?", (blocker,))
            for clock, expected in (
                ("2026-11-05T14:00", ("2026-11-05", 1)),
                ("2026-11-05T17:10", ("2026-11-06", 0)),
                ("2026-11-06T14:05", ("2026-11-06", 1)),
            ):
                now = datetime.fromisoformat(clock + "+08:00")
                task_id, = run_due_schedules(self.app, now)
                execute("UPDATE tasks SET status='success' WHERE id=?", (task_id,))
                self.assertEqual(run_due_schedules(self.app, now), [])
                row = query_one("SELECT run_date,window_index FROM schedule_runs WHERE id=? AND queue_state='waiting'",
                                (entry_id,))
                self.assertEqual(tuple(row), expected)
            self.client.post(f"/queue/{entry_id}/cancel", data={"csrf_token": self.csrf()})
            self.assertEqual(run_due_schedules(self.app, datetime(2026, 11, 6, 17, 10, tzinfo=BEIJING)), [])
            self.assertEqual(spawn.call_count, 3)

    def test_queue_recovers_into_an_open_window_after_missing_previous_window(self):
        from webapp.scheduler import run_due_schedules

        self.enqueue_for_alice()
        with self.app.app_context(), patch("webapp.scheduler.subprocess.Popen", return_value=Mock(pid=43212)) as spawn, \
             patch.object(Path, "symlink_to"):
            self.assertEqual(len(run_due_schedules(self.app, datetime(2026, 11, 4, 17, 15, tzinfo=BEIJING))), 1)
            row = query_one("SELECT window_index,queue_state FROM schedule_runs WHERE task_id IS NOT NULL")
            self.assertEqual(tuple(row), (1, None))
            spawn.assert_called_once()

    def test_queue_rolls_forward_when_worker_cannot_launch(self):
        from webapp.scheduler import run_due_schedules

        entry_id = self.enqueue_for_alice()
        with self.app.app_context(), patch("webapp.scheduler.subprocess.Popen", side_effect=OSError("spawn failed")), \
             patch.object(Path, "symlink_to"), self.assertLogs(self.app.logger, level="ERROR"):
            self.assertEqual(run_due_schedules(self.app, datetime(2026, 11, 4, 14, 0, tzinfo=BEIJING)), [])
            row = query_one("SELECT queue_state,window_index,task_id FROM schedule_runs WHERE id=?", (entry_id,))
            self.assertEqual(tuple(row), ("waiting", 1, None))

    def test_queue_stops_on_third_launch_failure_and_can_resume(self):
        from webapp.scheduler import run_due_schedules

        entry_id = self.enqueue_for_alice()
        with self.app.app_context(), patch("webapp.scheduler.subprocess.Popen", side_effect=OSError("fixture")), \
             patch.object(Path, "symlink_to"), self.assertLogs(self.app.logger, level="ERROR"):
            for slot in ("2026-11-04T14:00", "2026-11-04T17:00", "2026-11-05T14:00", "2026-11-05T17:00"):
                self.assertEqual(run_due_schedules(self.app, datetime.fromisoformat(slot + "+08:00")), [])
            detail = query_one("SELECT queue_state,failure_streak,pause_reason FROM schedule_runs WHERE id=?",
                               (entry_id,))
            self.assertEqual(tuple(detail), ("paused", 3, "failures"))
        with patch("webapp.task_queue.beijing_now", return_value=datetime(2026, 11, 5, 18, tzinfo=BEIJING)):
            self.client.post(f"/queue/{entry_id}/resume", data={"csrf_token": self.csrf()})
        with self.app.app_context():
            detail = query_one("SELECT queue_state,failure_streak,pause_reason FROM schedule_runs WHERE id=?",
                               (entry_id,))
            self.assertEqual(tuple(detail), ("waiting", 0, None))

    def test_completion_pauses_only_its_own_queue_entry(self):
        from webapp.scheduler import run_due_schedules
        from webapp.task_outcome import finish_task
        from webapp.db import transaction

        entry_id = self.enqueue_for_alice()
        with self.app.app_context(), patch("webapp.scheduler.subprocess.Popen", return_value=Mock(pid=43212)), \
             patch.object(Path, "symlink_to"):
            task_id, = run_due_schedules(self.app, datetime(2026, 11, 4, 14, tzinfo=BEIJING))
            with transaction() as db:
                finish_task(db, task_id, "completed", 0)
                finish_task(db, task_id, "failed", 1)
            self.assertEqual(run_due_schedules(self.app, datetime(2026, 11, 4, 17, tzinfo=BEIJING)), [])
            row = query_one("SELECT queue_state,failure_streak,pause_reason FROM schedule_runs WHERE id=?", (entry_id,))
            self.assertEqual(tuple(row), ("paused", 0, "completed"))
        self.assertIn("全部完成 · 已停止".encode(), self.client.get("/queue").data)

    def test_queue_pause_defer_resume_and_cancel(self):
        from webapp.scheduler import run_due_schedules

        entry_id = self.enqueue_for_alice()
        csrf = {"csrf_token": self.csrf()}
        active_window_time = datetime(2026, 11, 4, 14, 30, tzinfo=BEIJING)
        with patch("webapp.task_queue.beijing_now", return_value=active_window_time):
            self.assertIn("等待启动".encode(), self.client.get("/queue").data)
            paused = self.client.post(f"/queue/{entry_id}/pause", data=csrf, follow_redirects=True)
        self.assertIn("已暂停".encode(), paused.data)
        with self.app.app_context(), patch("webapp.scheduler.subprocess.Popen") as spawn:
            self.assertEqual(run_due_schedules(self.app, active_window_time), [])
            spawn.assert_not_called()
        with patch("webapp.task_queue.beijing_now", return_value=active_window_time):
            deferred = self.client.post(f"/queue/{entry_id}/defer", data=csrf, follow_redirects=True)
            self.assertIn("17:00 至 17:30".encode(), deferred.data)
            self.assertIn("已暂停".encode(), deferred.data)
        expired = datetime(2026, 11, 4, 18, 0, tzinfo=BEIJING)
        with patch("webapp.task_queue.beijing_now", return_value=expired):
            resumed = self.client.post(f"/queue/{entry_id}/resume", data=csrf, follow_redirects=True)
        self.assertIn(b"2026-11-05", resumed.data)
        self.assertIn("等待时段".encode(), resumed.data)
        canceled = self.client.post(f"/queue/{entry_id}/cancel", data=csrf, follow_redirects=True)
        self.assertIn("暂无等待请求".encode(), canceled.data)
        with self.app.app_context(), patch("webapp.scheduler.subprocess.Popen") as spawn:
            self.assertEqual(run_due_schedules(self.app, datetime(2026, 11, 5, 14, 30, tzinfo=BEIJING)), [])
            spawn.assert_not_called()

    def test_queue_admin_scope_is_explicit_and_csrf_protected(self):
        entry_id = self.enqueue_for_alice()
        self.assertEqual(self.client.get("/queue?scope=all").status_code, 403)
        self.client.post("/logout", data={"csrf_token": self.csrf()})
        self.login("admin", "AdminPass123")
        self.assertIn("暂无等待请求".encode(), self.client.get("/queue").data)
        self.assertEqual(self.client.post(f"/queue/{entry_id}/cancel", data={"csrf_token": self.csrf()}).status_code, 404)
        self.assertIn(b"alice", self.client.get("/queue?scope=all").data)
        self.assertEqual(self.client.post(f"/queue/{entry_id}/cancel?scope=all").status_code, 400)
        response = self.client.post(f"/queue/{entry_id}/cancel?scope=all",
                                    data={"csrf_token": self.csrf()}, follow_redirects=True)
        self.assertIn("已移出队列".encode(), response.data)

    def test_queue_upgrade_pauses_old_manual_requests_and_keeps_existing_quotas(self):
        from webapp.db import audit, init_db
        from webapp.scheduler import run_due_schedules

        user_id, profile_id = self.configure_profile('[["14:00", "15:00"], ["17:00", "17:30"]]')
        with self.app.app_context():
            schedule_id = query_one("SELECT id FROM task_schedules WHERE profile_id=?", (profile_id,))["id"]
            day = query_one("SELECT date('now','+8 hours') AS day")["day"]
            execute("UPDATE users SET max_profiles=10,max_active_tasks=5 WHERE id=?", (user_id,))
            execute("DROP INDEX idx_schedule_pending")
            execute("ALTER TABLE schedule_runs DROP COLUMN queue_state")
            for index in (0, 1):
                execute(
                    "INSERT INTO schedule_runs(schedule_id,run_date,window_index,created_at) VALUES(?,?,?,?)",
                    (schedule_id, day, index, utcnow()),
                )
            audit("waiting_task_requested", "schedule", schedule_id,
                  {"starts_at": f"{day}T14:00:00+08:00", "window_index": 0}, user_id)
            init_db()
            self.assertEqual(query_one("SELECT queue_state FROM schedule_runs WHERE window_index=0")[0], "paused")
            self.assertIsNone(query_one("SELECT queue_state FROM schedule_runs WHERE window_index=1")[0])
            self.assertEqual(tuple(query_one("SELECT max_profiles,max_active_tasks FROM users WHERE id=?", (user_id,))), (10, 5))
            with patch("webapp.scheduler.subprocess.Popen") as spawn:
                for clock in ("14:30", "17:15"):
                    self.assertEqual(run_due_schedules(self.app, datetime.fromisoformat(f"{day}T{clock}+08:00")), [])
                spawn.assert_not_called()

    def test_manual_start_without_schedule_runs_immediately(self):
        self.login("alice", "AlicePass123")
        user_id, profile_id = self.configure_profile()
        process = Mock(pid=43211)
        with patch("webapp.dashboard.subprocess.Popen", return_value=process) as popen, \
             patch.object(Path, "symlink_to", return_value=None):
            response = self.client.post(
                "/tasks",
                data={"csrf_token": self.csrf(), "profile_id": str(profile_id)},
                follow_redirects=False,
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(popen.call_count, 1)
        with self.app.app_context():
            self.assertEqual(
                query_one("SELECT COUNT(*) AS count FROM tasks WHERE user_id=?", (user_id,))["count"],
                1,
            )
            self.assertEqual(query_one("SELECT COUNT(*) AS count FROM schedule_runs")["count"], 0)

    def test_manual_start_inside_window_claims_window_and_blocks_auto_duplicate(self):
        self.login("alice", "AlicePass123")
        user_id, profile_id = self.configure_profile('[["14:00", "15:00"]]')
        fixed = datetime(2026, 11, 4, 14, 30, tzinfo=BEIJING)
        process = Mock(pid=43210)
        with patch("webapp.dashboard.beijing_now", return_value=fixed), \
             patch("webapp.scheduler.beijing_now", return_value=fixed), \
             patch("webapp.dashboard.subprocess.Popen", return_value=process) as popen, \
             patch.object(Path, "symlink_to", return_value=None):
            response = self.client.post(
                "/tasks",
                data={"csrf_token": self.csrf(), "profile_id": str(profile_id)},
                follow_redirects=False,
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(popen.call_count, 1)
        with self.app.app_context():
            task = query_one("SELECT id FROM tasks WHERE user_id=?", (user_id,))
            run = query_one("SELECT task_id FROM schedule_runs WHERE queue_state IS NULL")
            self.assertEqual(run["task_id"], task["id"])
            self.assertEqual(query_one("SELECT run_date FROM schedule_runs WHERE queue_state='waiting'")[0], "2026-11-05")
            execute("UPDATE tasks SET status='success' WHERE id=?", (task["id"],))
        with patch("webapp.dashboard.beijing_now", return_value=fixed), \
             patch("webapp.dashboard.subprocess.Popen") as second_popen:
            response = self.client.post(
                "/tasks",
                data={"csrf_token": self.csrf(), "profile_id": str(profile_id)},
                follow_redirects=True,
            )
        self.assertIn("已在任务队列中".encode(), response.data)
        second_popen.assert_not_called()
        with self.app.app_context():
            self.assertEqual(
                query_one("SELECT COUNT(*) AS count FROM tasks WHERE user_id=?", (user_id,))["count"],
                1,
            )

    def test_float_integer_config_is_written_as_integer(self):
        config = {section: values.copy() for section, values in DEFAULT_CONFIG.items()}
        config["tiku"]["min_interval_seconds"] = "3.0"
        output = Path(self.temp.name) / "config.ini"
        write_ini(config, output)
        parser_text = output.read_text(encoding="utf-8")
        self.assertIn("min_interval_seconds = 3", parser_text)
        self.assertNotIn("min_interval_seconds = 3.0", parser_text)


if __name__ == "__main__":
    unittest.main()
