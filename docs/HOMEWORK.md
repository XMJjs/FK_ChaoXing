# 作业自动答题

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

- **并发靠数据库兜底**：`homework_jobs` 上有部分唯一索引
  `uq_homework_active(user_id) WHERE status IN ('queued','running')`，
  两个请求同时通过「先查再插」时，只有一个能插入成功，另一个收到 409。
- **终态不可回退**：`queued → running` 用条件更新（`WHERE status='queued'`），
  runner 抢先写回 `success/failed` 后不会被覆盖回 `running`。
- **僵尸任务自动回收**：超过 30 分钟仍处于 `queued/running` 且进程已不在时，
  下次打开页面/创建任务会把它标记为 `failed`，避免永久 409。
- **停止会真的杀进程**：`stop` 记录的是 `pid`，有进程则 `taskkill /T /F`（非 Windows 用 SIGTERM）。
- **启动失败也清理**：`Popen` 抛异常时同样删除工作目录里的 `config.ini`/`cookies.txt`，
  并把任务标记 `failed`，不留下明文凭据。

## 5. 排障

| 现象 | 处理 |
|---|---|
| 列表为空 | 该课程确实没有作业；或页面结构变化 → 用 `dump` 导出 HTML 后对照 `parse_work_list` 调整 |
| 详情解析不到题目 | 先 `dump`，确认是不是「教师未创建完成该作业」或登录失效（会在日志里区分） |
| 覆盖率低 | 换题库 / 提高 `cover_rate` 前先补题库；必要时临时开 `random_fill` 但会掉正确率 |
| 提交返回失败 | 日志里有 `msg`；常见「答案不能为空」「重复提交」「登录失效」 |
| 想撤销误提交 | 本工具没有撤销能力，请到学习通网页端手动处理 |

## 6. 打包 exe（Windows 单人助手）

`ChaoxingSolo.spec` 与 `build_windows.ps1` 已补 hidden-import（`homework_cli`、
`api.homework`、`api.ocs_matcher`、`api.ocs_match`）并排除 matplotlib/numpy/scipy/pandas，
避免被无关的重量级依赖带进来：

```powershell
python -m pip install pyinstaller
powershell -File .\build_windows.ps1        # 产出 dist\ChaoxingSolo.exe
# 验证打包体确实带作业链路：
.\dist\ChaoxingSolo.exe --solo-homework list -c missing.ini --output out.json
# 期望 exit=2，且 out.json = {"ok": false, "error": "找不到配置文件：..."}
```

实测（PyInstaller 6.22.3）：`dist\ChaoxingSolo.exe` ≈ 49 MB，上述命令返回 exit 2 + 结构化 JSON。

## 7. 本次接入的已知限制

- 作业中心列表接口在各校部署上存在多个历史路径，实现按 **候选端点顺序尝试**
  （`getAllWork` → `stu-work` → `mooc2/work/list`），命中哪个会写日志。
  若你所在学校三者都不匹配，`dump` 出的 HTML 可直接用于新增解析分支。
- 提交接口固定 `addStudentWorkNewWeb`，失败不会自动改用其它路径，避免重复提交。
- 全部行为以「只保存」为默认，提交必须显式开启。
