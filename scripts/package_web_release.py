"""Build an allowlisted WebUI release and verify its extracted contents."""
import argparse
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import socket
import stat
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = (
    ".env.example", ".gitignore", "app.py", "serve.py", "main.py", "setup.py",
    "homework_cli.py",
    "gunicorn.conf.py", "requirements.txt", "pyproject.toml", "Dockerfile",
    "config_template.ini", "install.sh", "start.sh", "stop.sh", "status.sh",
    "logs.sh", "LICENSE", "VERSION", "BUILD_NUMBER", "README.md", "RELEASE_WEB.md", "CHANGELOG.md",
)
DIRECTORIES = ("api", "webapp", "ulearning", "resource", "deploy", "docs", "scripts", "tests")
FORBIDDEN_PARTS = {"__pycache__", ".git", "venv", "var", "build", "dist", "verification"}
FORBIDDEN_NAMES = {".env", "config.ini", "cookies.txt", "cache.json"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(command, cwd, env):
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, timeout=180)
    return {
        "command": [str(item) for item in command], "cwd": str(cwd),
        "exit": result.returncode,
        "stdout": result.stdout.decode("utf-8"), "stderr": result.stderr.decode("utf-8"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("VERSION must contain a numeric major.minor.patch version")
    release_name = f"chaoxing-webui-v{version}"
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    archive_path = output_dir / (release_name + ".zip")
    evidence = ROOT / "verification" / "web-release" / (release_name + datetime.now().strftime("-%Y%m%d-%H%M%S"))
    evidence.mkdir(parents=True, exist_ok=False)
    paths = [ROOT / name for name in ROOT_FILES]
    for directory in DIRECTORIES:
        paths.extend(
            path for path in (ROOT / directory).rglob("*")
            if path.is_file() and not FORBIDDEN_PARTS.intersection(path.relative_to(ROOT).parts)
            and path.suffix not in {".pyc", ".pyo", ".log", ".db", ".sqlite", ".sqlite3", ".exe"}
            and path.name not in FORBIDDEN_NAMES and not path.name.startswith("test_solo")
        )
    records = {}
    with ZipFile(archive_path, "x", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(paths):
            if path.is_symlink():
                raise RuntimeError(f"Release inputs must not be symlinks: {path}")
            relative = path.relative_to(ROOT).as_posix()
            original = path.read_bytes()
            data = original.replace(b"\r\n", b"\n") if path.suffix == ".sh" else original
            info = ZipInfo(f"{release_name}/{relative}")
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | (0o755 if path.suffix == ".sh" else 0o644)) << 16
            info.compress_type = ZIP_DEFLATED
            archive.writestr(info, data)
            records[relative] = {
                "sha256": sha(data), "bytes": len(data), "source_sha256": sha(original),
                "shell_newlines_normalized": original != data,
            }
        manifest = {
            "name": release_name, "edition": "web-source", "created_at": datetime.now().astimezone().isoformat(),
            "files": records,
            "excludes": ["live configuration", "user data", "logs", "virtualenv", "desktop edition", "verification history"],
        }
        archive.writestr(
            f"{release_name}/RELEASE_MANIFEST.json",
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )
    with ZipFile(archive_path) as archive:
        assert archive.testzip() is None
        for info in archive.infolist():
            path = PurePosixPath(info.filename)
            assert path.parts[0] == release_name and ".." not in path.parts
            assert not FORBIDDEN_PARTS.intersection(path.parts[1:])
            assert path.name not in FORBIDDEN_NAMES
            assert path.suffix not in {".exe", ".db", ".pyc", ".log"}
            if path.suffix == ".sh":
                assert (info.external_attr >> 16) & stat.S_IXUSR
                assert b"\r\n" not in archive.read(info)
        archive.extractall(evidence)
    extracted = evidence / release_name
    for relative, record in records.items():
        assert sha((extracted / relative).read_bytes()) == record["sha256"]
        assert sha((ROOT / relative).read_bytes()) == record["source_sha256"], "Original changed during packaging"
    assert (extracted / "resource/font_map_table.json").stat().st_size > 0
    assert (extracted / "webapp/templates/settings.html").is_file()
    assert (extracted / "webapp/static/app.js").is_file()
    # 作业答题由 Web 后台起子进程调用仓库根目录的 homework_cli.py，缺了它作业功能直接失效
    assert (extracted / "homework_cli.py").is_file(), "release must contain homework_cli.py"
    assert (extracted / "webapp/homework_runner.py").is_file()
    assert (extracted / "webapp/templates/homework.html").is_file()
    assert (extracted / "webapp/static/homework.js").is_file()
    assert (extracted / "docs/HOMEWORK.md").is_file()
    # 优学院模块同样要能在发布包里跑起来：入口、接口、模板、许可证一个都不能少
    assert (extracted / "ulearning/service.py").is_file(), "release must contain ulearning/service.py"
    assert (extracted / "ulearning/core/logic/courseware_manager.py").is_file()
    assert (extracted / "ulearning/LICENSE").is_file()
    assert (extracted / "webapp/ulearning.py").is_file()
    assert (extracted / "webapp/ulearning_runner.py").is_file()
    assert (extracted / "webapp/templates/ulearning.html").is_file()
    assert (extracted / "webapp/static/ulearning.js").is_file()
    assert (extracted / "docs/ULEARNING.md").is_file()
    env = {key: value for key, value in os.environ.items() if not key.startswith("CHAOXING_") and key != "PYTHONPATH"}
    env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "CHAOXING_DATA_DIR": str(evidence / "test-data")})
    validation_dependencies = ROOT / "verification/web-release/runtime-deps"
    if validation_dependencies.is_dir():
        env["PYTHONPATH"] = str(validation_dependencies)
    report = {
        "archive": str(archive_path.resolve()), "sha256": sha(archive_path.read_bytes()),
        "bytes": archive_path.stat().st_size, "payload_files": len(records),
        "crc_and_file_hashes": "passed", "private_files_excluded": True,
        "extracted_directory": str(extracted.resolve()),
        "commands": [],
    }
    for command in (
        [sys.executable, "-X", "utf8", "-m", "compileall", "-q", "main.py", "app.py", "serve.py",
         "homework_cli.py", "api", "webapp", "tests"],
        # 打包体里必须能真正 import 作业链路（不只是文件存在）
        [sys.executable, "-X", "utf8", "homework_cli.py", "--help"],
        [sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests", "-v"],
    ):
        result = run(command, extracted, env)
        report["commands"].append(result)
        if result["exit"]:
            raise RuntimeError(json.dumps(result, ensure_ascii=False))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    fixture_password = secrets.token_urlsafe(24)
    from cryptography.fernet import Fernet
    service_env = {
        **env, "CHAOXING_HOST": "127.0.0.1", "CHAOXING_PORT": str(port),
        "CHAOXING_SECRET_KEY": secrets.token_hex(32),
        "CHAOXING_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "CHAOXING_ADMIN_USER": "release-admin", "CHAOXING_ADMIN_PASSWORD": fixture_password,
        "CHAOXING_DATA_DIR": str(evidence / "http-data"),
    }
    base = f"http://127.0.0.1:{port}"
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    )
    with (evidence / "http.stdout.txt").open("wb") as stdout, (evidence / "http.stderr.txt").open("wb") as stderr:
        process = subprocess.Popen(
            [sys.executable, "-X", "utf8", "serve.py"], cwd=extracted, env=service_env,
            stdout=stdout, stderr=stderr, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            deadline = time.monotonic() + 30
            while True:
                if process.poll() is not None:
                    raise RuntimeError("Extracted HTTP service exited early")
                try:
                    with opener.open(base + "/healthz", timeout=1) as response:
                        health = json.load(response)
                    break
                except (OSError, urllib.error.URLError):
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.2)
            assert health["status"] == "ok"
            with opener.open(base + "/login", timeout=5) as response:
                login_html = response.read().decode()
            token = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', login_html).group(1)
            form = urllib.parse.urlencode({
                "username": "release-admin", "password": fixture_password, "csrf_token": token,
            }).encode()
            with opener.open(base + "/login", data=form, timeout=10) as response:
                dashboard = response.read().decode()
                assert response.status == 200 and "任务总览" in dashboard and "/login" not in response.url
            with opener.open(base + "/static/app.css", timeout=5) as response:
                assert response.status == 200 and len(response.read()) > 0
            # 作业答题页必须能在发布包里打开（曾因漏打包 homework_cli.py 而失效）
            with opener.open(base + "/homework", timeout=5) as response:
                homework_html = response.read().decode()
                assert response.status == 200 and "作业自动答题（测试）" in homework_html
            with opener.open(base + "/about", timeout=5) as response:
                about_html = response.read().decode()
                assert response.status == 200 and version in about_html and "使用须知与免责说明" in about_html
            with opener.open(base + "/static/homework.js", timeout=5) as response:
                assert response.status == 200 and len(response.read()) > 0
            with opener.open(base + "/ulearning", timeout=5) as response:
                ulearning_html = response.read().decode()
                assert response.status == 200 and "优学院课件" in ulearning_html
            with opener.open(base + "/static/ulearning.js", timeout=5) as response:
                assert response.status == 200 and len(response.read()) > 0
            report["http_smoke"] = {
                "command": [sys.executable, "-X", "utf8", "serve.py"],
                "healthz": health, "admin_login": "passed", "static_assets": "passed",
                "homework_page": "passed", "ulearning_page": "passed",
                "scheduler": "loaded; no live scheduled tasks configured",
            }
        finally:
            process.terminate()
            process.wait(timeout=15)
            report["http_service_exit_after_test_cleanup"] = process.returncode
    report["limits"] = [
        "Dependencies supplied by existing local Python; fresh Linux dependency installation not executed.",
        "No live platform account or AI credentials used.",
        "Time windows allow starts; ending a window does not stop running tasks.",
        "Business source files unchanged; only shell CRLF is normalized inside ZIP.",
    ]
    checksum = archive_path.with_suffix(".zip.sha256")
    checksum.write_text(f"{report['sha256']}  {archive_path.name}\n", encoding="ascii")
    report_path = archive_path.with_suffix(".verification.json")
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    assert sha(archive_path.read_bytes()) == report["sha256"]
    assert checksum.read_text(encoding="ascii").split()[0] == report["sha256"]
    json.loads(report_path.read_text(encoding="utf-8"))
    print(json.dumps({
        key: report[key] for key in ("archive", "sha256", "bytes", "payload_files", "http_smoke")
    }, ensure_ascii=False, indent=2))
    print(f"Verification: {report_path.resolve()}")
    print(f"Checksum: {checksum.resolve()}")


if __name__ == "__main__":
    main()
