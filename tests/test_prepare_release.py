import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts.prepare_release import draft_command, embedded_identity, ensure_newer_tag, prepare_assets, release_identity


class PrepareReleaseTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.identity = ("1.2.1", "4")
        self.web = self.root / "chaoxing-webui-v1.2.1.zip"
        self.exe = self.root / "ChaoxingSolo.exe"
        with ZipFile(self.web, "w") as archive:
            archive.writestr(self.web.stem + "/VERSION", "1.2.1\n")
            archive.writestr(self.web.stem + "/BUILD_NUMBER", "4\n")
        self.exe.write_bytes(b"Windows fixture")
        original = embedded_identity
        mock = patch("scripts.prepare_release.embedded_identity", side_effect=lambda path, kind:
                     self.identity if kind == "Windows EXE" else original(path, kind))
        mock.start()
        self.addCleanup(mock.stop)

    def test_preflight_generates_distinct_labels_and_standard_checksums(self):
        assets = prepare_assets(self.root, self.identity)
        self.assertEqual(dict(assets), {
            self.web: "Web ZIP / Build 4",
            self.web.with_suffix(".zip.sha256"): "Web ZIP SHA-256 / Build 4",
            self.exe: "Windows EXE / Build 4",
            self.exe.with_suffix(".exe.sha256"): "Windows EXE SHA-256 / Build 4",
        })
        for path in (self.web, self.exe):
            expected = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(path.with_suffix(path.suffix + ".sha256").read_text(), f"{expected}  {path.name}\n")
        self.assertEqual(prepare_assets(self.root, self.identity), assets)

    def test_wrong_build_does_not_generate_checksums(self):
        with self.assertRaisesRegex(ValueError, "was not built"):
            prepare_assets(self.root, ("1.2.1", "5"))
        self.assertFalse(list(self.root.glob("*.sha256")))

    def test_stale_checksum_is_not_overwritten(self):
        checksum = self.exe.with_suffix(".exe.sha256")
        checksum.write_text("stale\n")
        with self.assertRaisesRegex(ValueError, "does not match"):
            prepare_assets(self.root, self.identity)
        self.assertEqual(checksum.read_text(), "stale\n")
        self.assertFalse(self.web.with_suffix(".zip.sha256").exists())

    def test_project_metadata_must_match(self):
        (self.root / "VERSION").write_text("1.2.1\n")
        (self.root / "BUILD_NUMBER").write_text("4\n")
        (self.root / "pyproject.toml").write_text('[project]\nversion = "1.2.1"\n')
        self.assertEqual(release_identity(self.root), self.identity)
        (self.root / "VERSION").write_text("1.2.2\n")
        with self.assertRaisesRegex(ValueError, "pyproject.toml"):
            release_identity(self.root)

    def test_draft_requires_newer_numeric_tag_and_preserves_labels(self):
        ensure_newer_tag("1.2.10", "v1.2.9")
        for latest in ("v1.2.10", "v1.3.0", "nightly"):
            with self.subTest(latest=latest), self.assertRaises(ValueError):
                ensure_newer_tag("1.2.10", latest)
        notes = self.root / "Release Notes.md"
        notes.write_text("Release notes\n", encoding="utf-8")
        command = draft_command("1.2.1", [(self.exe, "Windows EXE / Build 4")], notes)
        self.assertEqual(command[:4], ["gh", "release", "create", "v1.2.1"])
        self.assertIn("--draft", command)
        self.assertIn("--verify-tag", command)
        self.assertIn(str(notes), command)
        self.assertEqual(command[-1], f"{self.exe}#Windows EXE / Build 4")
