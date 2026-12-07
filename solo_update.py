"""Replace a standalone Windows executable after its UI has exited."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from tempfile import mkdtemp

from api.updates import download_update, read_json, verify_file, write_json


def supported():
    return os.name == "nt" and bool(getattr(sys, "frozen", False))


def stage(asset):
    target = Path(sys.executable).resolve()
    # Stage beside the EXE so that both moves stay on the same volume.
    folder = Path(mkdtemp(prefix=".solo-update-", dir=target.parent))
    try:
        with (folder / "next.exe").open("xb") as output:
            download_update(asset, output)
        shutil.copyfile(target, folder / "helper.exe")
        write_json(folder / "plan.json", {
            "exe": target.name, "tag": asset.tag, "build": asset.build,
            "size": asset.size, "sha256": asset.sha256, "notes": asset.notes,
        })
        return folder
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def launch_helper(folder):
    return subprocess.Popen(
        [str(folder / "helper.exe"), "--solo-install-staged"], cwd=folder,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
    )


def discard(folder):
    shutil.rmtree(folder, ignore_errors=True)


def _restart(target):
    return subprocess.Popen(
        [str(target)], cwd=target.parent,
        env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
    )


def _wait_for_move(source, target, timeout=35):
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)


def apply_staged():
    folder = Path(sys.executable).resolve().parent
    if not supported() or not folder.name.startswith(".solo-update-"):
        return 2
    plan = read_json(folder / "plan.json")
    name = plan.get("exe")
    if not isinstance(name, str) or Path(name).name != name or not name.lower().endswith(".exe"):
        return 2
    target, incoming, backup = folder.parent / name, folder / "next.exe", folder / "previous.exe"
    receipt = target.with_name(target.name + ".update.json")
    ready = folder / "ready"
    moved = False
    child = None
    try:
        if not verify_file(incoming, plan["size"], plan["sha256"]):
            raise ValueError("Staged digest mismatch")
        _wait_for_move(target, backup)
        moved = True
        os.replace(incoming, target)
        write_json(receipt, {**plan, "folder": folder.name, "status": "installed"})
        child = _restart(target)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if ready.is_file():
                try:
                    backup.unlink(missing_ok=True)
                    (folder / "finished").touch()
                except OSError:
                    pass
                return 0
            if child.poll() is not None:
                break
            time.sleep(0.25)
        raise RuntimeError("Updated UI did not start")
    except (KeyError, OSError, ValueError, RuntimeError):
        try:
            if child is not None and child.poll() is None:
                subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"], timeout=10,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                child.wait(timeout=10)
            if moved:
                _wait_for_move(backup, target)
            write_json(receipt, {"status": "rolled_back", "folder": folder.name})
            (folder / "finished").touch()
            if moved or target.is_file():
                _restart(target)
        except (OSError, subprocess.TimeoutExpired):
            # Leave the backup on disk and make a failed recovery distinguishable from a rollback.
            write_json(receipt, {"status": "recovery_required", "folder": folder.name})
        return 1


def startup_notice(exe, tag, build):
    receipt = Path(str(exe) + ".update.json")
    installed = read_json(receipt)
    if installed.get("status") == "recovery_required":
        return {"recovery_required": True}
    if installed.get("status") == "rolled_back":
        receipt.unlink(missing_ok=True)
        return {"error": True}
    if (installed.get("status"), installed.get("tag"), installed.get("build")) != ("installed", tag, build):
        return {}
    folder = installed.get("folder", "")
    if not isinstance(folder, str) or not folder.startswith(".solo-update-") or Path(folder).name != folder:
        return {}
    ready = Path(exe).parent / folder / "ready"
    ready.touch()
    receipt.unlink(missing_ok=True)
    return {"notes": installed.get("notes", ""), "tag": tag, "build": build}


def cleanup(exe):
    for folder in Path(exe).parent.glob(".solo-update-*"):
        if folder.is_dir() and not folder.is_symlink() and (folder / "finished").is_file():
            shutil.rmtree(folder, ignore_errors=True)
