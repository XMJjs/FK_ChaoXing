import configparser
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import main
from api.ai_setup import ANSWER_MODES, CUSTOM_PROVIDERS, DEEPSEEK_SETUP, effective_answer_config
from api.answer import AI, SiliconFlow, Tiku
from solo import check_ai
from solo_ai import TIKU_DEFAULTS, validate_ai_config
from solo_gui import OPTION_HELP, SoloWindow, worker_command
from tests.test_ai_vision import answer_json


ROOT = Path(__file__).resolve().parents[1]


class AIValidationTests(unittest.TestCase):
    def values(self, **changes):
        return {**TIKU_DEFAULTS, "provider": "AI", "endpoint": "https://example.test/v1",
                "key": "fixture-key", "model": "fixture-model", **changes}

    def test_disabled_ai_accepts_unfinished_draft(self):
        validate_ai_config(self.values(provider="", endpoint="", key="", cover_rate="draft"))

    def test_valid_values_and_boundaries(self):
        validate_ai_config(self.values(cover_rate="0", delay="0.25", min_interval_seconds="0"))
        validate_ai_config(self.values(cover_rate="1", http_proxy="http://localhost:8888"))

    def test_numeric_validation(self):
        for key, values in (
            ("cover_rate", ("-0.1", "1.01", "nan", "inf", "bad")),
            ("delay", ("-1", "nan", "inf", "bad")),
            ("min_interval_seconds", ("-1", "1.5", "nan", "bad")),
        ):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    validate_ai_config(self.values(**{key: value}))

    def test_credentials_url_and_base_url_validation(self):
        for changes in (
            {"endpoint": ""}, {"key": ""}, {"model": ""},
            {"endpoint": "ftp://example.test/v1"},
            {"endpoint": "https://user:password@example.test/v1"},
            {"endpoint": "https://example.test/v1?key=secret"},
            {"endpoint": "https://example.test:bad/v1"},
            {"endpoint": "https://example.test/v1/chat/completions"},
            {"http_proxy": "not-a-proxy"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_ai_config(self.values(**changes))

    def test_siliconflow_requires_own_credentials(self):
        with self.assertRaises(ValueError):
            validate_ai_config(self.values(provider="SiliconFlow"))
        validate_ai_config(self.values(provider="SiliconFlow", siliconflow_key="key", siliconflow_model="model"))

    def test_manual_provider_rejected_but_other_legacy_preserved(self):
        with self.assertRaises(ValueError):
            validate_ai_config(self.values(provider="AI,TikuManual"))
        validate_ai_config(self.values(provider="TikuGo,TikuYanxi"))


class DesktopAISettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="solo ai ")
        self.config_path = Path(self.temp.name) / "config.ini"
        shutil.copyfile(ROOT / "solo_config_template.ini", self.config_path)
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.temp.cleanup()
            self.skipTest("Desktop widget tests require an available graphical display.")
        self.root.withdraw()
        self.app = SoloWindow(self.root, self.temp.name, self.config_path)

    def tearDown(self):
        self.app.close()
        self.temp.cleanup()

    def test_deepseek_mode_only_uses_its_own_key_and_retains_custom_values(self):
        self.activate_ai()
        self.app.save_config(show_message=False)
        self.app.values["service_mode"].set("DeepSeek")
        with self.assertRaisesRegex(ValueError, "DeepSeek API Key"):
            self.app.save_config(show_message=False)
        self.app.values["deepseek_key"].set("deepseek-fixture")
        self.app.values["http_proxy"].set("http://proxy.test")
        config = self.app.save_config(show_message=False)["tiku"]
        self.assertEqual(config["endpoint"], "https://example.test/v1")
        self.assertEqual(config["key"], "fixture%key")
        runtime = effective_answer_config(config)
        self.assertEqual((runtime["endpoint"], runtime["model"]), (DEEPSEEK_SETUP["endpoint"], DEEPSEEK_SETUP["model"]))
        self.assertEqual((runtime["key"], runtime["http_proxy"], runtime["ai_vision"]), ("deepseek-fixture", "", "true"))
        self.app.values["service_mode"].set(ANSWER_MODES["custom"])
        restored = effective_answer_config(self.app.save_config(show_message=False)["tiku"])
        self.assertEqual(restored["key"], "fixture%key")

    def activate_ai(self, provider="AI"):
        values = {"service_mode": ANSWER_MODES["custom"], "custom_provider": CUSTOM_PROVIDERS[provider],
                  "endpoint": "https://example.test/v1",
                  "key": "fixture%key", "model": "fixture-model",
                  "siliconflow_key": "silicon-key", "siliconflow_model": "silicon-model"}
        for key, value in values.items():
            self.app.values[key].set(value)

    def test_every_option_has_visible_inline_help_and_secrets_masked(self):
        self.assertEqual(set(self.app.values), set(self.app.help_labels))
        self.assertEqual(set(self.app.values), set(OPTION_HELP))
        for key, label in self.app.help_labels.items():
            self.assertTrue(label.cget("text").strip(), key)
        for key in ("password", "cookies", "key", "siliconflow_key", "deepseek_key"):
            self.assertTrue(self.app.widgets[key].cget("show"), key)
        self.assertEqual([self.app.tabs.tab(tab, "text") for tab in self.app.tabs.tabs()],
                         ["运行控制", "作业答题（测试）", "单人配置", "AI 答题", "优学院", "关于"])
        self.assertFalse(self.app.values["submit"].get())
        self.assertFalse(self.app.values["add_learning_count"].get())
        self.assertEqual(self.app.values["target_count"].get(), "100")
        self.assertEqual(self.app.values["bank_provider"].get(), "关闭答题")
        self.assertEqual(self.app.widgets["service_mode"].cget("state").string, "readonly")
        self.assertEqual(tuple(self.app.widgets["service_mode"].cget("values")), tuple(ANSWER_MODES.values()))
        self.assertEqual(self.app.values["notify_provider"].get(), "")

    def test_save_reload_and_worker_load_keep_all_fields_and_percent_key(self):
        self.activate_ai()
        self.app.values["submit"].set(True)
        self.app.values["check_llm_connection"].set(True)
        self.app.values["cover_rate"].set("0.8")
        self.app.values["delay"].set("0.25")
        self.app.values["min_interval_seconds"].set("5")
        before = self.app._tiku_values()
        self.app.save_config(show_message=False)
        self.app.values["key"].set("")
        self.app._load_config()
        self.assertEqual(self.app._tiku_values(), before)
        _, tiku, _ = main.load_config_from_file(self.config_path)
        self.assertEqual(tiku["key"], "fixture%key")
        self.assertEqual(tiku["cover_rate"], 0.8)
        self.assertEqual(tiku["delay"], 0.25)
        instance = Tiku.get_tiku_from_config(tiku, config_path=str(self.config_path))
        instance.init_tiku()
        self.assertIsInstance(instance, AI)
        self.assertEqual(instance.key, "fixture%key")
        self.assertEqual(instance.get_submit_params(), "")
        self.assertEqual(instance.COVER_RATE, 0.8)
        self.assertEqual(instance.judgement_select("正确"), True)

    def test_old_minimal_config_gets_defaults_and_does_not_enable_ai(self):
        self.config_path.write_text("[common]\nusername=fixture\n", encoding="utf-8")
        self.app._load_config()
        self.assertEqual(self.app.values["jobs"].get(), "1")
        self.assertEqual(self.app.values["bank_provider"].get(), "关闭答题")
        self.app.save_config(show_message=False)
        _, tiku, _ = main.load_config_from_file(self.config_path)
        self.assertEqual(tiku["provider"], "")
        self.assertIn("true_list", tiku)
        self.assertIn("false_list", tiku)

    def test_legacy_provider_kept_unknown_keys_pruned_and_schedule_removed(self):
        self.config_path.write_text(
            "[common]\nusername=fixture\n[tiku]\nprovider=TikuGo,TikuYanxi\n"
            "tokens=fixture-token\ntrue_list=custom-true\nfuture_setting=drop\n"
            "[schedule]\nenabled=true\n",
            encoding="utf-8",
        )
        self.app._load_config()
        self.app.save_config(show_message=False)
        config = configparser.ConfigParser()
        config.read(self.config_path, encoding="utf-8")
        self.assertEqual(config["tiku"]["provider"], "TikuGo,TikuYanxi")
        self.assertEqual(config["tiku"]["tokens"], "fixture-token")
        self.assertEqual(config["tiku"]["true_list"], "custom-true")
        self.assertNotIn("future_setting", config["tiku"])
        self.assertFalse(config.has_section("schedule"))

    def test_provider_switch_retains_both_credentials_and_disable_stops_provider(self):
        self.activate_ai("SiliconFlow")
        self.app.save_config(show_message=False)
        _, tiku, _ = main.load_config_from_file(self.config_path)
        instance = Tiku.get_tiku_from_config(tiku)
        instance.init_tiku()
        self.assertIsInstance(instance, SiliconFlow)
        self.app.values["service_mode"].set(ANSWER_MODES["bank"])
        self.app.save_config(show_message=False)
        self.app._load_config()
        self.assertEqual(self.app.values["key"].get(), "fixture%key")
        self.assertEqual(self.app.values["siliconflow_key"].get(), "silicon-key")
        self.assertEqual(self.app._tiku_values()["provider"], "")

    def test_bad_ai_rejected_before_task_process_and_preserves_config(self):
        self.activate_ai()
        self.app.values["course_list"].set("123")
        self.app.values["username"].set("fixture")
        self.app.values["password"].set("fixture")
        self.app.values["cover_rate"].set("nan")
        before = self.config_path.read_bytes()
        with patch("solo_gui.subprocess.Popen") as popen, patch("solo_gui.messagebox.showerror"):
            self.assertFalse(self.app.start_task())
            popen.assert_not_called()
        self.assertEqual(self.config_path.read_bytes(), before)

    def test_started_worker_receives_ai_config(self):
        self.activate_ai()
        self.app.values["course_list"].set("123")
        self.app.values["username"].set("fixture")
        self.app.values["password"].set("fixture")
        process = Mock()
        with patch("solo_gui.subprocess.Popen", return_value=process) as popen:
            self.assertTrue(self.app.start_task())
        command = popen.call_args.args[0]
        self.assertEqual(Path(command[1]).name, "solo.py")
        self.assertEqual(command[command.index("-c") + 1], str(self.config_path))
        _, tiku, _ = main.load_config_from_file(self.config_path)
        self.assertEqual(tiku["provider"], "AI")
        self.assertEqual(tiku["model"], "fixture-model")
        self.app.process = None

    def test_ai_check_timeout_and_invalid_result_cleaned_up(self):
        result = Path(self.temp.name) / "result.json"
        for payload, wait_error in (([], None), ({}, subprocess.TimeoutExpired("fixture", 90))):
            with self.subTest(payload=payload):
                result.write_text(json.dumps(payload), encoding="utf-8")
                process = Mock()
                if wait_error:
                    process.wait.side_effect = wait_error
                else:
                    process.wait.return_value = 0
                with patch("solo_gui.subprocess.Popen", return_value=process), \
                     patch("solo_gui.terminate_worker") as stop:
                    self.app._check_ai_worker(["fixture"], result)
                    stop.assert_called_once_with(process)
                self.assertFalse(self.app.ai_results.get_nowait()[0])
                self.assertFalse(result.exists())
                self.assertIsNone(self.app.ai_process)


class LocalAIHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append({"path": self.path, "body": body, "authorization": self.headers.get("Authorization")})
        if self.server.fail:
            self.send_response(401)
            data = b'{"error":{"message":"fixture unauthorized","type":"authentication_error"}}'
        else:
            self.send_response(200)
            system = next((item["content"] for item in body.get("messages", []) if item["role"] == "system"), "")
            if "Success:" not in system:
                content = "2"
            elif "at least two" in system:
                content = answer_json("示例答案", "其他")
            elif '"true" or "false"' in system:
                content = answer_json("true")
            else:
                content = answer_json("示例答案")
            data = json.dumps({"id": "fixture", "object": "chat.completion", "created": 0,
                               "model": body["model"], "choices": [{"index": 0, "finish_reason": "stop",
                               "message": {"role": "assistant", "content": content}}]}).encode("utf-8")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


class RealAITransportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="solo ai transport ")
        self.config_path = Path(self.temp.name) / "config.ini"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), LocalAIHandler)
        self.server.calls = []
        self.server.fail = False
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}/v1"
        self.proxy_patch = patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})
        self.proxy_patch.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.proxy_patch.stop()
        self.temp.cleanup()

    def write_config(self, provider):
        config = configparser.ConfigParser(interpolation=None)
        config["common"] = {"username": "fixture", "password": "fixture", "jobs": "1", "speed": "1"}
        config["tiku"] = {**TIKU_DEFAULTS, "provider": provider,
                          "endpoint": self.base_url, "key": "fixture%key", "model": "fixture-model",
                          "siliconflow_endpoint": self.base_url + "/chat/completions",
                          "siliconflow_key": "fixture-silicon", "siliconflow_model": "silicon-model",
                          "min_interval_seconds": "0"}
        with self.config_path.open("w", encoding="utf-8") as stream:
            config.write(stream)

    def test_runtime_factory_uses_saved_provider_and_real_http_for_both_providers(self):
        for provider in ("AI", "SiliconFlow"):
            with self.subTest(provider=provider):
                self.write_config(provider)
                common, config, _ = main.load_config_from_file(self.config_path)
                with patch.object(main, "Chaoxing") as chaoxing:
                    main.init_chaoxing(common, config, config_path=str(self.config_path))
                tiku = chaoxing.call_args.kwargs["tiku"]
                self.assertEqual(tiku.get_submit_params(), "1")
                for question_type in ("single", "multiple", "completion", "judgement"):
                    answer = tiku._query({"title": "模拟题", "type": question_type,
                                          "options": "A 示例答案\nB 其他"})
                    self.assertEqual(answer, {"multiple": "示例答案\n其他", "judgement": "true"}.get(
                        question_type, "示例答案"))
                call = self.server.calls[-1]
                self.assertEqual(call["path"], "/v1/chat/completions")
                self.assertEqual(call["body"]["model"], "fixture-model" if provider == "AI" else "silicon-model")
                self.assertEqual(call["authorization"], "Bearer fixture%key" if provider == "AI" else "Bearer fixture-silicon")

    def test_source_connection_worker_returns_structured_success_for_both_providers(self):
        for provider in ("AI", "SiliconFlow"):
            with self.subTest(provider=provider):
                self.write_config(provider)
                result_path = Path(self.temp.name) / "result.json"
                result = subprocess.run(
                    worker_command("--solo-ai-check", self.config_path) + ["--ai-output", str(result_path)],
                    cwd=self.temp.name, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45,
                )
                self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
                self.assertTrue(json.loads(result_path.read_text(encoding="utf-8"))["ok"])

    def test_failed_connection_is_not_reported_as_success_and_never_echoes_key(self):
        self.write_config("SiliconFlow")
        self.server.fail = True
        output = Path(self.temp.name) / "result.json"
        self.assertEqual(check_ai(self.config_path, output), 1)
        text = output.read_text(encoding="utf-8")
        self.assertFalse(json.loads(text)["ok"])
        self.assertNotIn("fixture-silicon", text)
        self.assertNotIn("fixture%key", text)

    def test_backend_value_error_does_not_leak_secret(self):
        self.write_config("AI")
        output = Path(self.temp.name) / "result.json"
        with patch.object(Tiku, "get_tiku_from_config", side_effect=ValueError("secret-fixture")):
            self.assertEqual(check_ai(self.config_path, output), 1)
        self.assertNotIn("secret-fixture", output.read_text(encoding="utf-8"))

    def test_disabled_or_missing_ai_is_validation_error_without_network(self):
        self.write_config("")
        output = Path(self.temp.name) / "result.json"
        self.assertEqual(check_ai(self.config_path, output), 2)
        self.assertFalse(json.loads(output.read_text(encoding="utf-8"))["ok"])
        self.assertEqual(self.server.calls, [])


if __name__ == "__main__":
    unittest.main()
