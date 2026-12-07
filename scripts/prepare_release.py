"""Validate the two release packages and optionally upload a GitHub draft."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import tomllib
from zipfile import BadZipFile, ZipFile


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "XMJjs/FK_ChaoXing"
IDENTITY_FILES = ("VERSION", "BUILD_NUMBER")
VERSION_PATTERN = r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}"


def release_identity(root):
    version, build = [(root / name).read_text(encoding="ascii").strip() for name in IDENTITY_FILES]
    if not re.fullmatch(VERSION_PATTERN, version):
        raise ValueError("VERSION must be a numeric major.minor.patch version")
    if not re.fullmatch(r"[1-9][0-9]{0,8}", build):
        raise ValueError("BUILD_NUMBER must be a positive integer of at most nine digits")
    with (root / "pyproject.toml").open("rb") as config:
        if tomllib.load(config)["project"]["version"] != version:
            raise ValueError("VERSION and pyproject.toml [project].version differ")
    return version, build


def embedded_identity(path, kind):
    if kind == "Web ZIP":
        with ZipFile(path) as archive:
            prefix = path.stem + "/"
            fields = [archive.read(prefix + name) for name in IDENTITY_FILES]
    else:
        try:
            from PyInstaller.archive.readers import CArchiveReader
        except ImportError as exc:
            raise ValueError("Install PyInstaller to inspect ChaoxingSolo.exe") from exc
        try:
            archive = CArchiveReader(str(path))
            fields = [archive.extract(name) for name in IDENTITY_FILES]
        except Exception as exc:
            raise ValueError("Could not read Windows EXE release metadata") from exc
    return tuple(field.decode("ascii").strip() for field in fields)


def prepare_assets(folder, identity):
    version, build = identity
    packages = ((folder / f"chaoxing-webui-v{version}.zip", "Web ZIP"),
                (folder / "ChaoxingSolo.exe", "Windows EXE"))
    assets, missing_checksums = [], []
    for path, kind in packages:
        if embedded_identity(path, kind) != identity:
            raise ValueError(f"{path.name} was not built for v{version} Build {build}")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        checksum = path.with_suffix(path.suffix + ".sha256")
        content = f"{digest}  {path.name}\n"
        if checksum.exists():
            if checksum.read_text(encoding="ascii") != content:
                raise ValueError(f"{checksum.name} does not match {path.name}; rebuild in a clean directory")
        else:
            missing_checksums.append((checksum, content))
        assets.extend(((path, f"{kind} / Build {build}"), (checksum, f"{kind} SHA-256 / Build {build}")))
    for checksum, content in missing_checksums:
        with checksum.open("x", encoding="ascii", newline="\n") as stream:
            stream.write(content)
    return assets


def draft_command(version, assets, notes):
    if not notes.is_file() or not notes.read_text(encoding="utf-8").strip():
        raise ValueError("Provide a nonempty UTF-8 release notes file")
    if any("#" in str(path) for path, _ in assets):
        raise ValueError("The artifact directory must not contain '#' when uploading a draft")
    return ["gh", "release", "create", f"v{version}", "--repo", REPOSITORY,
            "--verify-tag", "--draft", "--title", f"v{version}", "--notes-file", str(notes),
            *(f"{path}#{label}" for path, label in assets)]


def ensure_newer_tag(version, latest):
    match = re.fullmatch(f"v({VERSION_PATTERN})", latest)
    if not match:
        raise ValueError("Could not verify the latest public release tag")
    if tuple(map(int, version.split("."))) <= tuple(map(int, match[1].split("."))):
        raise ValueError(f"v{version} must be newer than {latest}; keep published releases unchanged")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact_dir", type=Path)
    parser.add_argument("--draft-notes", type=Path, metavar="FILE", help="create a draft with these notes using gh")
    args = parser.parse_args()
    try:
        version, build = release_identity(ROOT)
        assets = prepare_assets(args.artifact_dir.resolve(), (version, build))
        for path, label in assets:
            print(f"{label}: {path.name}", flush=True)
        if args.draft_notes:
            command = draft_command(version, assets, args.draft_notes.resolve())
            latest = subprocess.check_output(
                ["gh", "api", f"repos/{REPOSITORY}/releases/latest", "--jq", ".tag_name"], text=True,
            ).strip()
            ensure_newer_tag(version, latest)
            subprocess.run(command, check=True)
    except (OSError, ValueError, BadZipFile, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Release preparation failed: {exc}\n")


if __name__ == "__main__":
    main()
