<h1 align="center">学习任务台</h1>

<p align="center">超星学习通课程和任务管理 · Web 工作台 / Windows 单人助手</p>

<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="resource/readme-cover-still.png">
    <img src="resource/readme-cover.svg" width="900" alt="深色电路面板上，课程笔记本点亮时间轴与 Windows 终端">
  </picture>
</p>

<p align="center">
  <a href="#web-工作台">Web 工作台</a> ·
  <a href="#windows-单人助手">Windows 单人助手</a> ·
  <a href="#开发教程">开发教程</a> ·
  <a href="https://github.com/XMJjs/FK_ChaoXing/releases/latest">下载新版</a>
</p>

网页版支持多配置与时段队列；Windows 版免安装，使用本机单份配置。两版均可读取课程、查看运行日志，并可选配题库或 AI 服务。

两版都提供 **作业自动答题（测试）**，默认仅保存。请复核答案后再决定是否提交。详见 [作业答题](docs/HOMEWORK.md)和 [AI 接入指南](docs/AI_SETUP.md)。

## 使用教程

### Web 工作台

1. 在装有 Python 3.11+、`venv` 和 `tmux` 的 Linux 环境解压网页包，进入解压目录。
2. 执行 `bash install.sh` 并按提示配置，再执行 `bash start.sh`。
3. 在「任务配置」读取并选择课程，保存后到「任务总览」启动。
4. 作业：在「任务配置 → 作业自动答题」设定提交开关与覆盖率，再到独立页面「作业答题」拉取并作答。

[部署与更新说明](RELEASE_WEB.md)

### Windows 单人助手

1. 将 `ChaoxingSolo.exe` 放在可写目录并双击打开。
2. 在「单人配置」填写账号，读取并选择课程后保存。
3. 到「运行控制」启动任务。
4. 作业：在「单人配置 → 作业自动答题」调好参数，切到「作业答题」标签页拉取并作答。
5. 优学院：切到「优学院」页签，选站点、填优学院账号（与学习通不通用），读取课程后勾选并开始。详见 [优学院模块](docs/ULEARNING.md)。

从 `v1.2.0` 升级到 `v1.2.1` 请先退出程序，手动替换 EXE，并保留本机 `config.ini`。新版支持后续一键更新。

## 开发教程

在源码根目录激活 Python 虚拟环境后执行：

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Web：执行 `python setup.py`，将 `.env` 的 `CHAOXING_HOST` 设为 `127.0.0.1`，再运行 `python serve.py`。

Windows：用 `python solo.py` 调试；安装 PyInstaller 后，在 PowerShell 执行 `./build_windows.ps1`，产物位于 `dist/`。

维护者参见[发布流程](docs/RELEASING.md)。

## 关于与使用须知

由 [XMJjs](https://github.com/XMJjs) 与贡献者维护，基于 [Samueli924/chaoxing](https://github.com/Samueli924/chaoxing)，以 [GPL-3.0](LICENSE) 发布。本项目与超星及学校无隶属关系，仅限在获得授权的账号和课程中使用。请遵守平台及学校规定，使用及其后果由使用者自行承担。
