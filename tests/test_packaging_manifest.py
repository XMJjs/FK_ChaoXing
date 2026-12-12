# -*- coding: utf-8 -*-
"""网页发布包清单测试：新增功能所需的文件不能漏打包。

背景：作业答题由 Web 后台起子进程调用仓库根目录的 ``homework_cli.py``，
而 ``scripts/package_web_release.py`` 用白名单打包，漏了它会让发布包里的作业功能直接失效。
"""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import scripts.package_web_release as packaging  # noqa: E402


class WebReleaseManifestTests(unittest.TestCase):
    def test_homework_entrypoint_is_packaged(self):
        self.assertIn("homework_cli.py", packaging.ROOT_FILES)
        self.assertTrue((ROOT / "homework_cli.py").is_file())

    def test_docs_directory_is_packaged(self):
        self.assertIn("docs", packaging.DIRECTORIES)
        self.assertTrue((ROOT / "docs" / "HOMEWORK.md").is_file())

    def test_homework_web_assets_exist(self):
        for relative in (
            "webapp/homework.py",
            "webapp/homework_runner.py",
            "webapp/templates/homework.html",
            "webapp/static/homework.js",
            "api/homework.py",
            "api/ocs_matcher.py",
        ):
            with self.subTest(relative=relative):
                self.assertTrue((ROOT / relative).is_file(), relative)

    def test_runner_resolves_cli_next_to_project_root(self):
        """runner 用 PROJECT_ROOT 拼 homework_cli.py，路径必须真实存在。"""
        from webapp.homework import _cli_path

        path = _cli_path(ROOT)
        self.assertTrue(path.is_file(), path)
        self.assertEqual(path.name, "homework_cli.py")

    def test_allowlist_covers_every_root_entrypoint_used_by_webapp(self):
        """Web 侧真正会执行的根目录脚本都必须在白名单里。"""
        needed = {"app.py", "serve.py", "main.py", "homework_cli.py"}
        missing = needed - set(packaging.ROOT_FILES)
        self.assertFalse(missing, f"打包白名单缺少：{sorted(missing)}")

    def test_no_private_files_in_allowlist(self):
        forbidden = {".env", "config.ini", "cookies.txt", "cache.json"}
        self.assertFalse(forbidden & set(packaging.ROOT_FILES))

    def test_ulearning_module_is_packaged(self):
        """优学院模块是独立包，靠目錄白名单打包；漏了它网页版会直接报 ImportError。"""
        self.assertIn("ulearning", packaging.DIRECTORIES)
        self.assertTrue((ROOT / "ulearning" / "service.py").is_file())
        self.assertTrue((ROOT / "ulearning" / "LICENSE").is_file())
        for relative in (
            "webapp/ulearning.py",
            "webapp/ulearning_runner.py",
            "webapp/templates/ulearning.html",
            "webapp/static/ulearning.js",
            "docs/ULEARNING.md",
        ):
            with self.subTest(relative=relative):
                self.assertTrue((ROOT / relative).is_file(), relative)


if __name__ == "__main__":
    unittest.main(verbosity=2)
