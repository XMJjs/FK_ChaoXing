"""Shared desktop AI settings; answering stays in api.answer."""
import math
from urllib.parse import urlsplit

from api.ai_setup import effective_answer_config, provider_names


TIKU_DEFAULTS = {
    "provider": "",
    "service_mode": "",
    "deepseek_key": "",
    "check_llm_connection": "false",
    "submit": "false",
    "cover_rate": "0.9",
    "delay": "1",
    "tokens": "",
    "url": "",
    "go_authorization": "",
    "endpoint": "",
    "key": "",
    "model": "",
    "http_proxy": "",
    "ai_vision": "false",
    "min_interval_seconds": "3",
    "siliconflow_endpoint": "https://api.siliconflow.cn/v1/chat/completions",
    "siliconflow_key": "",
    "siliconflow_model": "",
    "true_list": "正确,对,√,是",
    "false_list": "错误,错,×,否,不对,不正确",
}
TIKU_BOOLEANS = {"check_llm_connection", "submit", "ai_vision"}
def validate_ai_config(config):
    config = effective_answer_config(config)
    providers = set(provider_names(config.get("provider", "")))
    if config.get("service_mode") == "deepseek" and not config["key"]:
        raise ValueError("请填写 DeepSeek API Key。")
    if "TikuManual" in providers:
        raise ValueError("桌面版不支持终端手动答题，请选择 AI、SiliconFlow 或关闭答题。")
    if not providers & {"AI", "SiliconFlow"}:
        return
    for key, label, maximum in (
        ("cover_rate", "最低覆盖率", 1),
        ("delay", "题目查询间隔", None),
    ):
        try:
            value = float(config.get(key, TIKU_DEFAULTS[key]))
            if not math.isfinite(value) or value < 0 or (maximum is not None and value > maximum):
                raise ValueError
        except (ValueError, TypeError):
            bounds = "0 到 1 之间的数值" if maximum == 1 else "大于等于 0 的有限数值"
            raise ValueError(f"{label}必须是{bounds}。") from None
    try:
        if int(config.get("min_interval_seconds", "3")) < 0:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("API 最小请求间隔必须是大于等于 0 的整数秒。") from None

    def validate_url(key, label):
        try:
            url = urlsplit(config.get(key, "").strip())
            if (
                url.scheme not in {"http", "https"} or not url.hostname
                or url.username or url.password or url.query or url.fragment
            ):
                raise ValueError
            url.port
        except ValueError:
            raise ValueError(f"{label}需为完整 HTTP(S) 地址，不能包含账号、密码、查询参数或片段。") from None

    for provider, prefix in (("AI", ""), ("SiliconFlow", "siliconflow_")):
        if provider not in providers:
            continue
        validate_url(prefix + "endpoint", provider + " 接口地址")
        for key, label in (("key", "API Key"), ("model", "模型名称")):
            if not config.get(prefix + key, "").strip():
                raise ValueError(f"请填写 {provider} 的{label}。")
    if "AI" in providers:
        if urlsplit(config["endpoint"]).path.rstrip("/").endswith(("/chat/completions", "/responses", "/messages")):
            raise ValueError("AI Endpoint 请填写基础地址（通常以 /v1 结尾），不要包含具体接口路径。")
        if config.get("http_proxy", "").strip():
            validate_url("http_proxy", "HTTP 代理")
