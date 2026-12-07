# 网页版发布包

发布包仅包含 WebUI 源码、静态资源和部署脚本，不包含桌面 EXE 或运行数据。版本变更见 [CHANGELOG.md](CHANGELOG.md)。

## 新安装

推荐在 Ubuntu/Debian 使用 Python 3.11–3.13：

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip tmux unzip
unzip chaoxing-webui-*.zip -d web-release
cd web-release/chaoxing-webui-*/
chmod +x install.sh start.sh stop.sh status.sh logs.sh
./install.sh
./start.sh
```

安装时设置管理员账号、密码和端口。默认通过 `http://服务器IP:8000` 访问，并在防火墙中放行所选端口。安装依赖需要网络；此包不是离线 Python 环境。服务通过 Waitress 运行，健康检查为 `/healthz`。

在用户配置页配置账号或 Cookie，读取课程并选择任务。答题来源可选「题库」「DeepSeek」「其他 AI 接入」。DeepSeek 只需填写官方 API Key；旧题库及自定义 AI 凭据仍可用。参见 [AI 接入指南](docs/AI_SETUP.md)。

「关于」页显示当前版本和使用须知。作业自动答题仍是测试功能，默认仅保存；请复核后再提交。

## 时段与时区

每个配置可设多个每日时段，例如 `14:00-15:00`、`17:00-17:30`，固定按北京时间（Asia/Shanghai，UTC+8）。仅保存时段不会启动。手动点击启动后，有时段的配置加入循环队列：当前在时段内则尝试立即启动，否则等待下一时段。每个时段最多启动一次，已经启动或错过时段都会顺延，可跨天；未配置时段则立即运行。已运行任务不会因时段结束而被中断。同配置不并发，活动任务配额不变。

## 更新已有部署

侧栏「任务队列」显示下一运行时段、等待原因与最近任务。暂停可恢复，顺延跳到下一时段，移出队列后不再启动；这些操作不停止已运行的任务。修改时段保留队列记录，清空时段则将其暂停。管理员可进入「全站队列」。升级保留现有队列状态；此前已出队的历史任务不会重新入队。很旧的版本升级时，可确认的旧等待请求会迁移为暂停。

1. 停止旧服务并备份整个部署目录，尤其是 `.env` 和 `var/`。
2. 更新包内代码、模板、静态资源和脚本，不覆盖原有 `.env`、`var/`、`venv/`。
3. 在原虚拟环境中执行 `./venv/bin/pip install -r requirements.txt`，再运行 `./start.sh`。
4. 验证登录、`/healthz` 和原有配置可读。遇到异常先停止服务，使用完整备份恢复代码与数据，不混用不同备份的数据库及加密密钥。

`.env` 中的 Fernet 密钥与用户配置配对，丢失后无法解密。不要公开 `.env`、数据库、Cookie、任务日志或配置文件。AI 调用可能收费，覆盖率不等于正确率。

## 校验与验证范围

压缩包旁的 `.sha256` 校验压缩包完整性；包内 `RELEASE_MANIFEST.json` 记录每个文件的 SHA256。发布时在本机解压并检查资源、运行回归测试和 HTTP 服务启动；发布验证结果另附 JSON 文件。

没有真实学习通账号或付费 AI 密钥参与发布验证。Windows 本机验证不代表已在 Linux 上实际完成安装；依赖下载和服务器防火墙需要在部署环境验证。
