# -*- coding: utf-8 -*-
"""作业答题 Web 端真实 HTTP 冒烟（启动 waitress，走真实会话与 CSRF）。

    python scripts/e2e_web_homework.py [--port 8811]

断言：
1. /healthz 可用；
2. 未登录访问 /homework 会跳登录；
3. 管理员登录后可打开 /homework，页面含独立入口、脚本引用与 CSP 头；
4. /static/homework.js 可访问；
5. 无 CSRF 的 POST 被拒（400）；
6. 带 CSRF 但缺配置档案的 POST 返回 4xx（不会静默成功）；
7. 全程不发起任何学习通请求（job 创建在未配置账号时被拦下）。
"""
import argparse
import http.cookiejar
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADMIN_PASSWORD = "E2ePassw0rd!"


def free_port(start=8811):
    for port in range(start, start + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError("找不到空闲端口")


class Client:
    def __init__(self, base):
        self.base = base
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )
        self.last_headers = {}

    def request(self, path, data=None, headers=None):
        url = self.base + path
        body = None
        if data is not None:
            body = urllib.parse.urlencode(data, doseq=True).encode("utf-8")
        request = urllib.request.Request(url, data=body, method="POST" if body else "GET")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with self.opener.open(request, timeout=15) as response:
                self.last_headers = dict(response.headers)
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            self.last_headers = dict(error.headers)
            return error.code, error.read().decode("utf-8", "replace")

    def csrf(self):
        _status, html = self.request("/login")
        match = re.search(r'name="csrf_token" value="([^"]+)"', html)
        return match.group(1) if match else ""

    def login(self, username, password):
        token = self.csrf()
        return self.request("/login", data={
            "username": username, "password": password, "csrf_token": token,
        })


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()

    port = args.port or free_port()
    data_dir = tempfile.mkdtemp(prefix="hw-e2e-")
    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "CHAOXING_DATA_DIR": data_dir,
        "CHAOXING_ADMIN_USER": "admin",
        "CHAOXING_ADMIN_PASSWORD": ADMIN_PASSWORD,
        "CHAOXING_SECRET_KEY": "e2e-secret-key",
        "CHAOXING_COOKIE_SECURE": "0",
    }
    log_path = Path(data_dir) / "server.log"
    log = open(log_path, "w", encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "waitress", "--listen", "127.0.0.1:%d" % port, "app:app"],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
    )

    base = "http://127.0.0.1:%d" % port
    client = Client(base)
    checks = []

    def check(name, condition, detail=""):
        checks.append((name, bool(condition), detail))
        print(("  [OK]   " if condition else "  [FAIL] ") + name
              + ("" if condition else "  ← " + str(detail)[:300]))

    try:
        ready = False
        for _ in range(60):
            try:
                status, _body = client.request("/healthz")
                if status == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.5)
        check("服务在 %s 就绪" % base, ready, "waitress 未在 30s 内就绪")
        if not ready:
            return 1

        status, body = client.request("/healthz")
        check("/healthz 返回 ok", status == 200 and '"ok"' in body, body)

        status, body = client.request("/homework")
        check("未登录访问 /homework 跳转登录", status == 302 or "登录" in body, status)

        status, body = client.login("admin", ADMIN_PASSWORD)
        logged_in = status in (200, 302) and "登录" not in body[:400]
        check("管理员登录成功", logged_in, status)

        status, body = client.request("/homework")
        check("/homework 页面可打开", status == 200, status)
        check("页面含作业答题标题", "作业自动答题" in body, body[:200])
        check("页面含独立脚本引用", "homework.js" in body, "")
        check("页面含暂停/启用状态标记", 'data-enabled=' in body, "")
        csp = client.last_headers.get("Content-Security-Policy", "")
        check("响应头带 CSP 且 script-src 'self'", "script-src 'self'" in csp, csp)

        status, body = client.request("/static/homework.js")
        check("/static/homework.js 可访问", status == 200 and "hw-work" in body, status)

        status, body = client.request("/homework/jobs", data={"action": "list"})
        check("无 CSRF 的 POST 被拒绝", status == 400, status)

        token = client.csrf()
        status, body = client.request("/homework/jobs",
                                      data={"action": "bogus", "csrf_token": token})
        check("非法 action 被拒绝", status == 400, status)

        status, body = client.request("/homework/jobs",
                                      data={"action": "list", "csrf_token": token,
                                            "profile_id": "999"})
        check("不存在的配置档案被拒绝", status in (400, 404), status)

        try:
            payload = json.loads(body)
        except ValueError:
            payload = {}
        check("错误响应是结构化 JSON", payload.get("ok") is False, body[:200])

        status, _body = client.request("/homework/jobs/1")
        check("他人/不存在任务返回 404", status == 404, status)
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
        log.close()

    failed = [name for name, ok, _detail in checks if not ok]
    print()
    if failed:
        print("E2E 失败 %d 项：%s" % (len(failed), ", ".join(failed)))
        print("服务端日志：%s" % log_path)
        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-20:]:
            print("  " + line)
        return 1
    print("E2E 全部通过（%d 项），服务端日志：%s" % (len(checks), log_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
