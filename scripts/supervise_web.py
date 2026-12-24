"""Single-instance supervisor used by start.sh for verified in-place updates."""
from contextlib import closing
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api.updates import read_json, verify_file, write_json
from webapp.env import load_env


ROOT_FILES = {
    ".env.example", ".gitignore", "BUILD_NUMBER", "VERSION", "LICENSE", "README.md", "CHANGELOG.md",
    "RELEASE_WEB.md", "Dockerfile", "app.py", "serve.py", "main.py", "homework_cli.py", "setup.py",
    "gunicorn.conf.py", "requirements.txt", "pyproject.toml", "config_template.ini",
    "install.sh", "start.sh", "stop.sh", "status.sh", "logs.sh",
}
SOURCE_DIRS = {"api", "webapp", "ulearning", "resource", "deploy", "docs", "scripts", "tests"}
RESERVED = {".env", ".git", ".web-update", "var", "venv", "config.ini", "cookies.txt", "cache.json", "__pycache__"}
MAX_EXPANDED = 192 * 1024 * 1024


class ManualUpdateRequired(ValueError):
    pass


def stage_zip(archive_path, plan, staging):
    tag = plan["tag"]
    if not re.fullmatch(r"v\d{1,6}\.\d{1,6}\.\d{1,6}", tag):
        raise ValueError("Invalid release tag")
    prefix = "chaoxing-webui-" + tag
    files, seen = [], set()
    with ZipFile(archive_path) as archive:
        entries = archive.infolist()
        if len(entries) > 5000 or sum(entry.file_size for entry in entries) > MAX_EXPANDED:
            raise ValueError("Unexpected archive size")
        for entry in entries:
            raw = entry.filename.rstrip("/")
            path = PurePosixPath(raw)
            kind = stat.S_IFMT(entry.external_attr >> 16)
            if (not path.parts or path.parts[0] != prefix or raw != path.as_posix()
                    or "\\" in raw or ":" in raw or ".." in path.parts
                    or kind not in {0, stat.S_IFREG, stat.S_IFDIR}):
                raise ValueError("Unsafe archive member")
            if entry.is_dir():
                continue
            relative = PurePosixPath(*path.parts[1:])
            if not relative.parts or relative.as_posix().casefold() in seen:
                raise ValueError("Duplicate archive member")
            seen.add(relative.as_posix().casefold())
            if relative.as_posix() == "RELEASE_MANIFEST.json":
                continue
            if ({part.casefold() for part in relative.parts} & RESERVED or
                    (relative.as_posix() not in ROOT_FILES and
                     not (len(relative.parts) > 1 and relative.parts[0] in SOURCE_DIRS))):
                raise ValueError("Archive contains files outside the program")
            destination = staging.joinpath(*relative.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, destination.open("xb") as target:
                shutil.copyfileobj(source, target)
            destination.chmod(0o755 if destination.suffix == ".sh" else 0o644)
            files.append(relative.as_posix())
    if ("v" + (staging / "VERSION").read_text().strip(), int((staging / "BUILD_NUMBER").read_text())) != (
        tag, plan["build"]
    ):
        raise ValueError("Archive identity mismatch")
    for name in ("serve.py", "webapp/__init__.py", "scripts/supervise_web.py"):
        if name not in files:
            raise ValueError("Incomplete program archive")
    return files


def copy_atomic(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        shutil.copy2(source, temp)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def backup_db(source, destination):
    with closing(sqlite3.connect(source)) as old, closing(sqlite3.connect(destination)) as new:
        old.backup(new)


class Supervisor:
    def __init__(self, root, database, port):
        self.root = root
        self.database = database
        self.port = port
        self.control = root / ".web-update"
        self.control.mkdir(mode=0o700, exist_ok=True)
        self.pending = self.control / "pending.json"
        self.result = self.control / "result.json"
        self.release = self.control / "release.zip"
        self.backup = self.control / "backup"
        self.journal = self.control / "journal.json"
        self.child = None
        self.stopping = False

    def stop(self):
        if self.child is None or self.child.poll() is not None:
            return
        self.child.terminate()
        try:
            self.child.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait(timeout=5)

    def start(self):
        env = {**os.environ, "CHAOXING_MANAGED_UPDATES": "1" if self.supports_updates() else "0",
               "PYTHONPYCACHEPREFIX": str(self.control / "bytecode"), "PYTHONDONTWRITEBYTECODE": "1"}
        self.child = subprocess.Popen(
            [sys.executable, str(self.root / "serve.py")], cwd=self.root, env=env,
        )

    def supports_updates(self):
        return (self.database.parent != self.root and not self.database.parent.is_relative_to(self.control)
                and not self.database.is_symlink()
                and os.environ.get("CHAOXING_HOST", "0.0.0.0") in {"0.0.0.0", "127.0.0.1", "localhost"}
                and bool(os.environ.get("CHAOXING_SECRET_KEY") and os.environ.get("CHAOXING_ENCRYPTION_KEY")))

    def ready(self, plan):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deadline = time.monotonic() + 25
        while not self.stopping and time.monotonic() < deadline and self.child.poll() is None:
            try:
                with opener.open(f"http://127.0.0.1:{self.port}/healthz", timeout=1) as response:
                    health = json.load(response)
                if (health.get("status"), health.get("tag"), health.get("build")) == (
                    "ok", plan["tag"], plan["build"]
                ):
                    return True
            except (OSError, ValueError):
                pass
            time.sleep(0.3)
        return False

    def rollback(self):
        journal = read_json(self.journal)
        if not journal:
            raise RuntimeError("Cannot recover update journal")
        for name, existed in journal["files"].items():
            destination = self.root / name
            if existed:
                copy_atomic(self.backup / "files" / name, destination)
            else:
                destination.unlink(missing_ok=True)
        if journal["database"]:
            backup_db(self.backup / "database.sqlite3", self.database)
        self.journal.unlink()

    def check_targets(self, names, staged):
        requirements = self.root / "requirements.txt"
        if "requirements.txt" not in names or requirements.read_bytes() != (staged / "requirements.txt").read_bytes():
            raise ManualUpdateRequired("此版本修改了依赖，请下载更新包并手动升级。")
        for name in names:
            target = self.root / name
            if target.is_relative_to(self.database.parent):
                raise ManualUpdateRequired("新版文件与自定义数据目录重叠，请手动升级。")
            if target.resolve() != target or (target.exists() and not target.is_file()):
                raise ValueError("Update would replace a linked or non-file path")

    def apply(self):
        plan = read_json(self.pending)
        was_stopped = False
        result = {"id": plan.get("id"), "state": "failed"}
        try:
            if not self.supports_updates():
                raise ManualUpdateRequired("当前部署不支持自动覆盖，请手动升级。")
            if not verify_file(self.release, plan["size"], plan["sha256"]):
                raise ValueError("Staged digest mismatch")
            with tempfile.TemporaryDirectory(dir=self.control) as directory:
                staged = Path(directory)
                names = stage_zip(self.release, plan, staged)
                self.check_targets(names, staged)
                self.stop()
                was_stopped = True
                shutil.rmtree(self.backup, ignore_errors=True)
                self.backup.mkdir(mode=0o700)
                existed = {}
                for name in names:
                    target = self.root / name
                    existed[name] = target.exists()
                    if existed[name]:
                        copy_atomic(target, self.backup / "files" / name)
                has_db = self.database.is_file()
                if has_db:
                    backup_db(self.database, self.backup / "database.sqlite3")
                write_json(self.journal, {"files": existed, "database": has_db})
                for name in names:
                    copy_atomic(staged / name, self.root / name)
                self.start()
                if not self.ready(plan):
                    raise RuntimeError("Updated service was not ready")
                result.update(state="installed", tag=plan["tag"], build=plan["build"], notes=plan["notes"])
                write_json(self.result, result)
                self.journal.unlink()
        except Exception as exc:
            print(f"Web update failed: {type(exc).__name__}", flush=True)
            if self.journal.is_file():
                self.stop()
                self.rollback()
            write_json(self.result, {"id": plan.get("id"), "state": "failed", "error": str(exc)
                       if isinstance(exc, ManualUpdateRequired) else "未安装新版，原有版本已保留或恢复。"})
            if was_stopped and not self.stopping:
                self.start()
        finally:
            if not self.journal.exists():
                self.release.unlink(missing_ok=True)
                shutil.rmtree(self.backup, ignore_errors=True)
                self.pending.unlink(missing_ok=True)

    def run(self):
        if self.journal.is_file():
            receipt = read_json(self.pending).get("id")
            result = read_json(self.result)
            if receipt and result.get("id") == receipt and result.get("state") == "installed":
                self.journal.unlink()
            else:
                self.rollback()
                write_json(self.result, {"id": receipt, "state": "failed"})
        if self.pending.is_file() and read_json(self.result).get("state") in {"installed", "failed"}:
            if read_json(self.result).get("id") == read_json(self.pending).get("id"):
                self.release.unlink(missing_ok=True)
                self.pending.unlink()
                shutil.rmtree(self.backup, ignore_errors=True)
        elif read_json(self.result).get("state") == "downloading" and not self.pending.exists():
            write_json(self.result, {**read_json(self.result), "state": "failed"})
        self.start()
        try:
            while not self.stopping:
                if self.pending.is_file():
                    self.apply()
                if self.child.poll() is not None:
                    return self.child.returncode
                time.sleep(0.4)
        finally:
            self.stop()
        return 0


def main():
    load_env()
    data = Path(os.environ.get("CHAOXING_DATA_DIR", ROOT / "var")).resolve()
    supervisor = Supervisor(ROOT, data / "chaoxing_web.db", int(os.environ.get("CHAOXING_PORT", "8000")))

    def stop(_signum, _frame):
        supervisor.stopping = True

    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    return supervisor.run()


if __name__ == "__main__":
    raise SystemExit(main())
