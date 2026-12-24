# Changelog

All notable changes to this project are documented here.

## [1.2.3] - 2026-12-24

- 修复 Web 发布包无法安装的问题：依赖名由不存在的 `machineid` 更正为 PyPI 正式包 `py-machineid`。
- 修复优学院配置独立表单保存失败的问题：没有先填写学习通账号时，也可以单独保存优学院账号。
- 修复优学院五层课件树重复嵌套 `<li>` 导致页面结构异常的问题。
- 修复 Web 自动更新白名单遗漏 `ulearning/`，从旧版自动更新到新版时不再丢失优学院模块。

## [1.2.2] - 2026-12-12

- Windows 单人助手新增「优学院」页签：读取课程与教材、按课程/教材勾选、反刷课检测与全刷模式，日志实时回显。
- 课件学习逻辑派生自 UCourseAuto（AGPL-3.0-only），放在独立 `ulearning/` 包并附 `UPSTREAM.txt` 与许可证原文。
- 优学院配置写入 EXE 同目录 `ucourse_data/`，换账号或站点时清空已解析课件树，避免串用进度。
- 网页版新增「优学院」页与 `/ulearning` 接口：五层课件树（课程/教材/章/节/页面）多级勾选、按文档/题目/纯文本分别设定时长区间、小节冷却、反刷课检测与全刷模式，任务在后台子进程运行并实时回显日志。
- 优学院账号保存在用户加密配置的 `[ulearning]` 段，只在任务期间写入临时工作目录，任务结束即删除；答案优先取平台参考答案，缺失时复用「任务配置 → 答题服务」的题库或 AI 补答。
- 网页发布包白名单补上 `ulearning/` 目录，构建时会校验模块入口、模板、静态资源与许可证均已打入，并实测 `/ulearning` 页面可打开。
- 优学院令牌失效时自动重新登录，不再要求先手动「读取课程」；账号或密码缺一项时直接给出可读报错，而不是抛 `KeyError`。

## [1.2.1] - 2026-12-07

- Check for updates automatically in Web and Windows, verify downloads against GitHub's SHA-256 digest, and show release notes after an in-app update.
- Add one-click installation to Windows and managed single-instance Web deployments, with active-task checks and rollback on startup failure. Manual downloads remain available.
- Standardize release tags, package checksums and edition-specific asset labels. Update checks accept both legacy and descriptive build labels.
- Upgrade from any v1.2.0 build manually once. Build 3 can find the newer tag, but its installer cannot verify the descriptive build labels.

## [1.2.0] - 2026-12-07

- Mark homework answering as a test feature, clarify the save and submit actions, and show a risk warning before submission.
- Add an About screen to both editions with project and upstream credits, version, license, and usage notices.
- Unify the Windows build around `ChaoxingSolo.spec` and use versioned Web release archives.
- Require machine-readable AI answer and failure formats; invalid or missing AI answers are not randomly filled or automatically submitted.
- Add a three-option answer source picker (question bank, DeepSeek, other AI) to WebUI and Windows settings. DeepSeek fixes the official endpoint and deepseek-flash model, with its own API key and built-in vision.

- Add homework auto-answering: a standalone `api/homework.py` protocol/runner layer, a shared `homework_cli.py` entry (also exposed as `solo.py --solo-homework`), a Web page at `/homework` with `homework_jobs` background runner, and a new「作业答题」tab in the Windows desktop assistant. Defaults to save-only; submitting requires an explicit switch, and answers are matched by the ported OCS matcher (`api/ocs_match`).
- Homework jobs now share the per-profile activity lock with course tasks, so one account cannot run a study task and a homework job at the same time.
- Image questions are handled explicitly: `<img>` is no longer written into the bank query text, image-only options are marked `[图片]`, and text answers are never guessed against multiple image options (letter answers still resolve by position).
- Optional AI vision sends interleaved text and image attachments for homework and chapter quizzes. It detects Responses, Chat Completions, or Anthropic Messages and leaves unanswered image questions blank without automatic submission.
- Web release packaging now includes `homework_cli.py` and `docs/`, and the packaged tree is verified by running `homework_cli.py --help`.
- Homework now handles reading-comprehension groups: children are expanded and queried with passage context, coverage is counted per sub-question, and the parent answer is packed by `item_id` when submitting. Query failures, unsupported group structures and zero-hit batches no longer write an empty draft, and reading questions with missing answers are saved but never auto-submitted.
- Stopping a homework job keeps the profile occupied (`stopping`) until the whole process tree has exited, then writes the terminal state and cleans temporary files.
- The Windows desktop assistant shares one run slot between course tasks and homework jobs, claimed before the worker thread starts.
- Added a queue for manually requested runs, with pause, resume, defer and cancel controls, plus an administrator-wide view.
- Keep manually enabled queues active through successful launches and missed Beijing-time windows until paused or removed.
- Redesign the responsive WebUI workspace, task records, queue, settings, account forms and administration.
- Restyle the Windows desktop UI and add a compact README with an animated cover.
- Consolidate release history and remove the local verification archive dependency from web packaging.

## [1.1.0] - 2026-11-30

### Added

- Multi-user WebUI with administrator controls, configuration profiles, course discovery, task isolation, and audit logs.
- Per-profile daily run windows interpreted in `Asia/Shanghai`, including `14:00-15:00` and `17:00-17:30` style schedules. Saving a window never creates a task; a manual start outside the window creates one waiting request for the next window.
- Per-profile task locking and schedule gating prevent the same account configuration from running concurrently; manual starts outside configured windows wait for the next scheduled window.
- Single-user Windows desktop UI with account-based course loading, AI answering, option-level help, notifications, and task history.
- AI and SiliconFlow configuration paths with connection testing and documented credentials.
- GitHub CI for Linux and Windows, plus a manual Windows EXE build workflow.

### Changed

- Consolidated displayed task, audit, worker, and history timestamps on Beijing time.
- Kept desktop configuration compact and excluded WebUI login, multi-user, multi-profile, and scheduling features.
- Removed `pip install .` guidance because `setup.py` is an interactive deployment configuration tool.
- Synchronized project metadata to version `1.1.0`.

### Fixed

- Restored automatic completion-question answering after the upstream port.
- Added completion-aware video handling and bounded verification retries.
- Selectively adapted upstream PR #650 for opt-in full-duration media replay, without the upstream course-order and learning-count changes.
- Prevented known secret-bearing configuration and runtime files from entering source control.

## [1.0.0]

- Initial standalone WebUI with user management, course selection, task logs, and deployment scripts.
