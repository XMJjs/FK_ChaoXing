# 作业自动答题（测试）

测试功能可能漏答或误答。默认仅保存，提交前请逐题复核。提交可能记录成绩且不一定能撤回，使用后果由使用者自行承担。

Web 工作台与 Windows 单人助手共用同一套作业逻辑，两个入口、一份实现：

| 入口 | 位置 | 说明 |
|---|---|---|
| Web | 侧栏「作业答题」→ `/homework` | 独立页面：配置选择、作业列表、解析自检、仅保存、直接提交、执行结果与日志 |
| Windows | 「作业答题」标签页 | 同功能桌面版；参数在「单人配置 → 作业自动答题」 |
| 命令行 | `homework_cli.py` / `solo.py --solo-homework` | Web 与桌面都用它干活，便于脚本化与排障 |

## 1. 处理链路

```
登录（沿用主流程 SessionManager 会话）
  └─ 课程列表（common.course_list 过滤）
      └─ 作业列表（多个候选端点，命中即用）
          └─ 作业详情 HTML → decode_questions_info 解析题目
              └─ 题库 query_all → OCS 匹配器落位（api/ocs_matcher）
                  └─ 覆盖率 → pyFlag 决策（提交 / 仅保存）
                      └─ addStudentWorkNewWeb 提交 → 解析返回
```

关键点：

- **题目解析复用**：与章节测验同一个 `api/decode.py`，所以字体反爬（`cxSecretStyle`）同样生效。
- **答案落位替换**：不再用「字符子序列 + 0.8 相似度」，改用移植的 OCS 匹配内核
  （归一化精确匹配、答案⊇选项方向约束、符号/标点消歧、多选领先度消歧）。
- **提交表单复用**：`api/base.build_work_submit_form`，填空题仍走 `answerEditor{id}{i}` +
  `tiankongsize{id}`，与章节测验完全一致。

## 2. 配置项（`[homework]`）

| 键 | 默认 | 含义 |
|---|---|---|
| `submit` | `false` | `true` 才允许直接提交；`false` 一律只保存（`pyFlag=1`） |
| `cover_rate` | `0.9` | 提交所需最低题库覆盖率，`0`–`1` |
| `max_works` | `20` | 单次最多处理作业数，`1`–`100` |
| `only_undone` | `true` | 只处理未交作业 |
| `random_fill` | `false` | 题库未命中时随机作答（会降低正确率） |
| `delay` | `1` | 每份作业之间的等待秒数 |

> 覆盖率 ≠ 正确率。默认只保存，就是让你先看「解析自检」的覆盖率与题目数，确认后再提交。

## 3. 命令行

```bash
# 列出全部课程作业（只读）
python homework_cli.py -c config.ini list --output works.json

# 解析自检：抓题 + 覆盖率，不写学习通（与正式作答共用同一套筛选：only_undone / --work-id / max_works）
python homework_cli.py -c config.ini answer --dry-run --work-id 123456 --output report.json

# 仅保存（覆盖配置）
python homework_cli.py -c config.ini answer --save-only --work-id 123456

# 直接提交（覆盖配置，谨慎）
python homework_cli.py -c config.ini answer --submit --work-id 123456

# 导出作业原始 HTML（页面结构变动时排障）
python homework_cli.py -c config.ini dump --work-id 123456 --dump-dir ./dump
```

退出码：`0` 成功 / `1` 登录失败 / `2` 配置问题 / `3` 执行失败。
`--output` 省略时输出 `HOMEWORK_JSON:{...}` 一行。

## 4. Web 接口（页面内部使用，需登录 + CSRF）

| 方法与路径 | 说明 |
|---|---|
| `GET /homework` | 页面 |
| `POST /homework/jobs` | 创建任务：`action=list\|answer`、`profile_id`、`work_id`（可多次）、`dry_run`、`mode=save\|submit` |
| `GET /homework/jobs/<id>` | 状态与结果（前端 1.5s 轮询） |
| `GET /homework/jobs/<id>/log` | 日志尾部（最多 200KB） |
| `POST /homework/jobs/<id>/stop` | 标记停止（不杀进程，避免半提交） |

约束：同一用户同时只允许 1 个作业任务；`work_id` 只接受纯 ASCII 数字（≤32 位）；
每个任务跑完由 `webapp/homework_runner.py` 删除 `config.ini`、`cookies.txt`、结果 JSON。

### 并发与状态机

- **与课程任务共用一把锁**：`webapp/db.active_profile_run(profile_id)` 同时查
  `tasks`（课程任务，状态 `queued/running/stopping`）与 `homework_jobs`（作业任务，
  状态 `queued/running`）。课程任务启动路径（`dashboard` / `scheduler`）与作业创建路径
  都走它，因此**同一个配置档案同一时刻只能有 1 个活动运行体**，不会出现「一边学习一边答作业」。
  作业侧另有一次插入后复核（`late_conflict`），把两个入口同时发起的窗口压到最小。
- **停止期间仍占位**：`POST /homework/jobs/<id>/stop` 先把状态置为 `stopping`（继续占用配置档案），
  再按**进程组**终止（POSIX `killpg` / Windows `taskkill /T /F`），并等待进程真正退出
  （`STOP_WAIT_SECONDS`，默认 3s）。确认退出后才写 `stopped` 并清理临时文件；
  未退出就返回 `202 {status: "stopping"}`，配置保持占用，课程任务无法抢同一个账号。
  超时仍卡在 `stopping` 的任务会由回收器（30 分钟、进程已不在）转成 `stopped`。
- **桌面端同一把锁**：`solo_gui` 用 `run_owner`/`run_active` 在**起线程之前**占位，
  课程任务与作业答题双向拦截，重复点击、启动失败都会正确归还。
- **并发靠数据库兜底**：`homework_jobs` 上有部分唯一索引
  `uq_homework_active(user_id) WHERE status IN ('queued','running','stopping')`，
  两个请求同时通过「先查再插」时，只有一个能插入成功，另一个收到 409。
- **终态不可回退**：`queued → running` 用条件更新（`WHERE status='queued'`），
  runner 抢先写回 `success/failed` 后不会被覆盖回 `running`。
- **僵尸任务自动回收**：超过 30 分钟仍处于 `queued/running` 且进程已不在时，
  下次打开页面/创建任务会把它标记为 `failed`，避免永久 409。
- **停止会真的杀进程**：`stop` 记录的是 `pid`，有进程则 `taskkill /T /F`（非 Windows 用 SIGTERM）。
- **启动失败也清理**：`Popen` 抛异常时同样删除工作目录里的 `config.ini`/`cookies.txt`，
  并把任务标记 `failed`，不留下明文凭据。

## 5. 阅读理解题怎么处理

作业里可能夹着阅读理解：父题只有一段材料和若干小题，**没有 title**。直接把父题丢给
`query_all()` 会 `KeyError: 'title'`，整批答案被清空，还会用空答案写一次「仅保存」。
现在的处理与章节测验（`Chaoxing.study_work`）共用同一套函数：

| 环节 | 实现 |
|---|---|
| 展开小题 | `api.base.expand_answerable_questions()`（父题的 `children` 提成可作答列表） |
| 查题库 | 只查小题；小题 `title` 已带「阅读材料 + 小题题干」上下文 |
| 落位 | `api.base.match_reading_child_answer()`（单选/多选/判断/填空分别处理） |
| 覆盖率 | 按**小题**计数（父题本身不计分） |
| 提交 | `build_work_submit_form` → `_build_reading_answer` 按 `item_id` 聚合成父题答案 JSON |

安全约束：

- 题库查询异常 → **不写答卷**（避免空草稿覆盖平台记录），任务标失败并给出原因；
- 可作答题目零命中 → 同样不写；
- 阅读小题有缺答 → 强制「仅保存」，**不会自动正式提交**；
- 平台返回「阅读回顾页」或含无法识别的题组（`reading_unsupported` / `grouped` / `unknown`）
  → 直接拒绝作答并说明原因。

## 6. 图片题怎么处理（题干配图 / 图片选项）

学习通的图片题有两种，处理规则不同：

| 情况 | 解析结果 | 作答规则 |
|---|---|---|
| 题干配图（选项是文字） | 题干去掉图，仅记录 `images.stem = 1` | 照常按文字匹配、按文本书库查询 |
| 选项是纯图片 | 选项记为 `[图片]` 占位（`images.options` 计数） | **只有题库给字母答案（A/AC）时才按位置落位**；文本答案一律视为未命中 |
| 图 + 文混排选项 | 选项文本保留文字，另加 `[图片]` 标记 | 按文字部分匹配（比对前会摘掉标记），标记仅用于识别 |

要点：

- 题干里的 `<img src="...">` **不再写入**题目文本——否则题库查询串里会带一串 URL，
  命中率与缓存键都会被害；
- 两个以上选项都是图片时，任何图片都会归一成同一个占位串（相似度 100%），
  所以**不做文本比对、直接判为未命中**，宁可少答也不乱选；
- 汇总里会给出 `image_questions`（含图题数）、`image_options`（图片选项数）、
  `image_skipped`（因图片无法比对而跳过的题数），日志同时打印跳过原因；

使用 `AI` 题库时，可在网页版或 Windows 版开启「AI 图片识别」（`[tiku] ai_vision = true`）。
选择支持视觉的模型后，独立作业和章节测验会把阅读材料、题干和选项中的文字、图片按原顺序发送给配置的服务。
首次识图依次尝试 Responses、Chat Completions、Anthropic Messages，之后优先复用识图成功的协议。
图片读取失败、识别失败或模型返回无效选项时留空，不随机填，也不会自动交卷。
模型按固定 JSON 返回 `status`、`answers`、`error`。日志记录 `IMAGE_UNREADABLE`（图片不可读）、
`INSUFFICIENT_CONTEXT`（题目材料不足）、`NO_CONFIDENT_ANSWER`（无法确定）等错误码；
解释文字、格式错误和拒答不会被写入答案，也不会被缓存。

DeepSeek 的注册、充值、建密钥与两端配置步骤见 [AI 配置指南](AI_SETUP.md)。

## 7. 排障

| 现象 | 处理 |
|---|---|
| 列表为空 | 该课程确实没有作业；或页面结构变化 → 用 `dump` 导出 HTML 后对照 `parse_work_list` 调整 |
| 详情解析不到题目 | 先 `dump`，确认是不是「教师未创建完成该作业」或登录失效（会在日志里区分） |
| 覆盖率低 | 换题库 / 提高 `cover_rate` 前先补题库；必要时临时开 `random_fill` 但会掉正确率 |
| 提交返回失败 | 日志里有 `msg`；常见「答案不能为空」「重复提交」「登录失效」 |
| 想撤销误提交 | 本工具没有撤销能力，请到学习通网页端手动处理 |

## 8. 打包（Windows exe / 网页发布包）

**Windows exe**：`ChaoxingSolo.spec` 与 `build_windows.ps1` 已补 hidden-import
（`homework_cli`、`api.homework`、`api.ocs_matcher`、`api.ocs_match`）。

**网页发布包**：`scripts/package_web_release.py` 是白名单打包，`homework_cli.py`
与 `docs/` 已加入；打包过程会断言 `homework_cli.py` 存在、`compileall` 覆盖它、
并在解压目录实跑 `python homework_cli.py --help`，避免「文件漏打包 → 线上作业功能失效」。

```powershell
python -m pip install pyinstaller
powershell -File .\build_windows.ps1        # 产出 dist\ChaoxingSolo.exe
# 验证打包体确实带作业链路：
.\dist\ChaoxingSolo.exe --solo-homework list -c missing.ini --output out.json
# 期望 exit=2，且 out.json = {"ok": false, "error": "找不到配置文件：..."}
```

实测（PyInstaller 6.22.3）：`dist\ChaoxingSolo.exe` ≈ 49 MB，上述命令返回 exit 2 + 结构化 JSON。

## 9. 本次接入的已知限制

- 作业中心列表接口在各校部署上存在多个历史路径，实现按 **候选端点顺序尝试**
  （`getAllWork` → `stu-work` → `mooc2/work/list`），命中哪个会写日志。
  若你所在学校三者都不匹配，`dump` 出的 HTML 可直接用于新增解析分支。
- 提交接口固定 `addStudentWorkNewWeb`，失败不会自动改用其它路径，避免重复提交。
- 全部行为以「只保存」为默认，提交必须显式开启。
