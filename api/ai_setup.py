from api.vision import DEEPSEEK_ENDPOINT, DEEPSEEK_MODEL


ANSWER_MODES = {"bank": "题库", "deepseek": "DeepSeek", "custom": "其他 AI 接入"}
BANK_PROVIDERS = {
    "": "关闭答题", "TikuYanxi": "言溪题库", "TikuLike": "LIKE 知识库",
    "TikuAdapter": "TikuAdapter", "TikuGo": "TikuGo",
}
CUSTOM_PROVIDERS = {"AI": "自定义 AI", "SiliconFlow": "SiliconFlow"}


def provider_names(value):
    return tuple(name.strip() for name in value.split(",") if name.strip())


def answer_mode(config):
    mode = config.get("service_mode")
    if mode in ANSWER_MODES:
        return mode
    return _legacy_mode(config.get("provider", ""))


def _legacy_mode(provider):
    return "custom" if set(provider_names(provider)) & CUSTOM_PROVIDERS.keys() else "bank"


def provider_choices(config, mode):
    options = dict(BANK_PROVIDERS if mode == "bank" else CUSTOM_PROVIDERS)
    previous = config.get("provider", "")
    names = provider_names(previous)
    if (config.get("service_mode") in {None, "", "deepseek"} and len(names) > 1 and _legacy_mode(previous) == mode
            and all(name in BANK_PROVIDERS or name in CUSTOM_PROVIDERS for name in names)):
        options[previous] = f"保留原回退顺序：{' → '.join(names)}"
    selected = previous if previous in options else next(iter(options))
    return options, selected


def apply_answer_selection(config, mode, provider):
    if mode not in ANSWER_MODES:
        raise ValueError("请选择有效的答题服务。")
    if mode == "deepseek":
        config["service_mode"] = mode
        return
    options, _ = provider_choices(config, mode)
    if provider not in options:
        raise ValueError("请选择有效的服务提供方。")
    config.update(service_mode="" if "," in provider else mode, provider=provider)


def effective_answer_config(config):
    mode = config.get("service_mode")
    if mode == "deepseek":
        return {
            **config, "provider": "AI", "endpoint": DEEPSEEK_ENDPOINT, "model": DEEPSEEK_MODEL,
            "key": config.get("deepseek_key", "").strip(), "http_proxy": "", "ai_vision": "true",
        }
    allowed = {"bank": BANK_PROVIDERS, "custom": CUSTOM_PROVIDERS}.get(mode)
    if allowed is not None and config.get("provider", "") not in allowed:
        return {**config, "provider": ""}
    return config


DEEPSEEK_SETUP = {
    "endpoint": DEEPSEEK_ENDPOINT,
    "model": DEEPSEEK_MODEL,
    "platform": "https://platform.deepseek.com/",
    "billing": "https://platform.deepseek.com/top_up",
    "keys": "https://platform.deepseek.com/api_keys",
    "models": "https://api-docs.deepseek.com/zh-cn/quick_start/pricing",
    "vision_note": "固定使用官方接口和 deepseek-flash，支持文字与图片。",
    "privacy_note": "题干、选项及图片会发送给所选 AI 服务，调用可能计费。请妥善保管 API Key，复核答案后再提交。",
    "steps": (
        ("注册或登录", "打开 DeepSeek 开放平台，注册或登录。", "platform"),
        ("充值余额", "进入充值页，按平台提示充值，确认余额到账。", "billing"),
        ("创建 API Key", "在 API Keys 页面创建密钥，在本程序中填入 API Key。", "keys"),
        ("保存配置", "选择 DeepSeek，只填写刚创建的 API Key。", None),
    ),
}
