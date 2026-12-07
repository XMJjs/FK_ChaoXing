# 发布流程

每次公开发布都递增版本标签，例如 `v1.2.0` → `v1.2.1`。`VERSION` 与 `pyproject.toml` 的项目版本同步修改；`BUILD_NUMBER` 使用递增整数，两端从同一提交构建。已发布的版本保留原附件，新修复发新版本。仅提高构建号不适合作为公开升级策略。`v1.2.0 Build 3` 只能从纯 `Build N` 标签读取构建号，升级至 `v1.2.1` 需要手动换包。

## 构建和验证

在安装项目依赖和 PyInstaller 的 Windows 环境执行，`dist/v1.2.1` 应为本次发布的独立目录：

```powershell
python -m unittest discover -s tests
python scripts/package_web_release.py --output-dir dist/v1.2.1
python -m PyInstaller --noconfirm --distpath dist/v1.2.1 --workpath build/v1.2.1 ChaoxingSolo.spec
python scripts/prepare_release.py dist/v1.2.1
```

最后一步核对 ZIP 和 EXE 的内嵌版本、生成或验证 SHA-256，并列出四个附件：

| 文件名 | GitHub 显示标签 |
| --- | --- |
| `chaoxing-webui-v1.2.1.zip` | `Web ZIP / Build N` |
| `ChaoxingSolo.exe` | `Windows EXE / Build N` |
| `chaoxing-webui-v1.2.1.zip.sha256` | `Web ZIP SHA-256 / Build N` |
| `ChaoxingSolo.exe.sha256` | `Windows EXE SHA-256 / Build N` |

其中 `N` 来自 `BUILD_NUMBER`。真实文件名供客户端识别和下载，显示标签只用于区分附件和保留构建号。不要上传本地配置、日志或验证报告。

## 创建草稿并发布

1. 将构建所用提交的 Git 标签推送到 GitHub。准备 UTF-8 发布说明，写清改动、升级限制和必要的迁移步骤。客户端更新后会显示 Release 正文。
2. 登录 GitHub CLI，执行 `python scripts/prepare_release.py dist/v1.2.1 --draft-notes release-notes.md`。脚本要求标签已存在于远端，且版本高于最新公开版，只创建草稿。
3. 在 GitHub 检查正文、四个附件及其标签，再将草稿发布为最新正式版。公开后用上一公开版检查能否发现新版，并验证 Web、Windows 下载包的校验值。
