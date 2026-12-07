# DeepSeek AI 配置指南

1. 在 [DeepSeek 开放平台](https://platform.deepseek.com/) 注册或登录。使用开放平台账户，不是往聊天应用充值。
2. 打开[充值页](https://platform.deepseek.com/top_up)，按平台提示选择金额和支付方式，确认余额到账。调用按实际用量计费，查看[官方模型与计费](https://api-docs.deepseek.com/zh-cn/quick_start/pricing)。
3. 打开 [API Keys](https://platform.deepseek.com/api_keys) 创建密钥。只将它填入本程序的 API Key 输入框，不要分享到聊天、截图、日志或仓库。
4. 网页版进入「任务配置 → 答题服务」；Windows 版进入「AI 答题」。在「答题来源」选择 `DeepSeek`，填写自己的 API Key 后保存。程序固定使用 `https://api.deepseek.com` 和 `deepseek-flash`，无需设置地址或模型。
5. Windows 版点「测试 AI 连接」；网页版可勾选「启动时检查 AI 连接」并查看任务日志。连接检查只验证文字。DeepSeek 模式已启用识图，作业页的「解析自检」可查看是否解析到图片，不写入答卷，也不代表 AI 已实际识别。

「题库」可选择题库或关闭答题；「其他 AI 接入」可配置自定义接口或 SiliconFlow。自定义 AI 识图需启用「AI 图片识别」并选择支持视觉的模型。升级后原有配置仍可使用；切换到 DeepSeek 时需单独填写官方 Key，原 AI 凭据不会迁移或被覆盖。

DeepSeek 接入按 Responses → Chat Completions → Anthropic Messages 的顺序探测，并复用成功的协议。题目和识图所需的图片会发给所选服务，可能产生费用。覆盖率不是正确率，建议复核后再提交。

识图在日志中显示可机器识别的失败码，例如 `IMAGE_UNREADABLE`（看不清）、`INSUFFICIENT_CONTEXT`（材料不全）或 `NO_CONFIDENT_ANSWER`（无法确定）。失败题留空，不随机填，不自动提交不完整的答卷。
