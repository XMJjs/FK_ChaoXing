"""桌面端单档案配置：默认值、加载、精简保存与校验。

桌面版只维护一份配置，不包含登录/注册、管理员、多档案与定时任务。
保存时只写出本模块声明的字段，避免历史遗留键无限膨胀。
"""
import configparser
import math
from pathlib import Path
from urllib.parse import urlsplit

from solo_ai import TIKU_DEFAULTS, validate_ai_config


COMMON_DEFAULTS = {
    "use_cookies": "false",
    "username": "",
    "password": "",
    "cookies": "",
    "user_agent": "",
    "course_list": "",
    "speed": "1",
    "jobs": "1",
    "video_mode": "normal",
    "force_video_time": "false",
    "notopen_action": "retry",
    "retry_interval": "1",
    "add_learning_count": "false",
    "target_count": "100",
}

NOTIFICATION_DEFAULTS = {
    "provider": "",
    "url": "",
    "tg_chat_id": "",
}

# 作业自动答题（「作业答题」标签页 / homework_cli.py 共用）
HOMEWORK_DEFAULTS = {
    "enabled": "true",
    "submit": "false",
    "cover_rate": "0.9",
    "max_works": "20",
    "only_undone": "true",
    "random_fill": "false",
    "delay": "1",
}

DEFAULTS = {
    "common": COMMON_DEFAULTS,
    "tiku": TIKU_DEFAULTS,
    "notification": NOTIFICATION_DEFAULTS,
    "homework": HOMEWORK_DEFAULTS,
}

BOOL_FIELDS = {
    ("common", "use_cookies"),
    ("common", "force_video_time"),
    ("common", "add_learning_count"),
    ("tiku", "check_llm_connection"),
    ("tiku", "submit"),
    ("tiku", "ai_vision"),
    ("homework", "enabled"),
    ("homework", "submit"),
    ("homework", "only_undone"),
    ("homework", "random_fill"),
}

NOTIFICATION_PROVIDERS = ("", "ServerChan", "Qmsg", "Bark", "Telegram")

# GUI 里的扁平键名 -> 配置节/键名，避免 tiku.provider 与 notification.provider 冲突。
FLAT_MAP = {
    "notify_provider": ("notification", "provider"),
    "notify_url": ("notification", "url"),
    "notify_tg_chat_id": ("notification", "tg_chat_id"),
    # homework.submit / cover_rate / delay 与 tiku 同名，必须走前缀键名避免覆盖
    "homework_enabled": ("homework", "enabled"),
    "homework_submit": ("homework", "submit"),
    "homework_cover_rate": ("homework", "cover_rate"),
    "homework_max_works": ("homework", "max_works"),
    "homework_only_undone": ("homework", "only_undone"),
    "homework_random_fill": ("homework", "random_fill"),
    "homework_delay": ("homework", "delay"),
}

COMMENTS = {
    ("common", "use_cookies"): "true=使用 Cookie 登录并忽略账号密码；false=使用账号密码",
    ("common", "user_agent"): "自定义任务 User-Agent；留空使用内置兼容值",
    ("common", "course_list"): "课程 ID，英文逗号分隔；留空表示全部课程",
    ("common", "speed"): "播放倍速，1 为原速，最大 2",
    ("common", "jobs"): "同时处理的章节数，1-16",
    ("common", "video_mode"): "normal=只续播未完成视频；replay_all=全部从头播放",
    ("common", "force_video_time"): "true=重看已完成音视频并累积完整时长（会忽略 normal 续播）",
    ("common", "notopen_action"): "未开放任务点：retry=稍后重试；continue=跳过",
    ("common", "retry_interval"): "失败章节重试等待秒数",
    ("common", "add_learning_count"): "任务完成后是否继续增加章节学习次数",
    ("common", "target_count"): "增加学习次数时的目标总次数",
    ("tiku", "service_mode"): "bank=题库；deepseek=DeepSeek；custom=其他 AI；留空兼容旧配置",
    ("tiku", "deepseek_key"): "仅 DeepSeek 模式使用官方 API Key，不读取其他 AI 的 Key",
    ("tiku", "provider"): "题库或其他 AI 的提供方；DeepSeek 模式忽略本项",
    ("tiku", "tokens"): "TikuYanxi / TikuLike 的 Token，多个用英文逗号分隔",
    ("tiku", "url"): "TikuAdapter 适配器地址",
    ("tiku", "endpoint"): "AI 基础地址，通常以 /v1 结尾",
    ("tiku", "ai_vision"): "图片题使用视觉模型：依次检测 Responses、Chat Completions、Anthropic Messages",
    ("tiku", "min_interval_seconds"): "同一 AI 实例请求的最小间隔秒数，0 表示不限",
    ("tiku", "siliconflow_endpoint"): "硅基流动完整请求地址（含 /v1/chat/completions）",
    ("tiku", "true_list"): "判断题判为“正确”的答案词，英文逗号分隔",
    ("tiku", "false_list"): "判断题判为“错误”的答案词，英文逗号分隔",
    ("notification", "provider"): "ServerChan / Qmsg / Bark / Telegram；留空关闭通知",
    ("notification", "url"): "推送服务 URL（含密钥，请勿分享配置）",
    ("notification", "tg_chat_id"): "仅 Telegram 使用",
    ("homework", "enabled"): "false=暂停作业答题（页面只读，不执行作答）",
    ("homework", "submit"): "true=覆盖率达标即提交作业；false=只保存不提交（推荐先自检）",
    ("homework", "cover_rate"): "作业提交所需的最低题库覆盖率，0-1",
    ("homework", "max_works"): "单次最多处理的作业份数，1-100",
    ("homework", "only_undone"): "true=只处理未交作业",
    ("homework", "random_fill"): "true=题库未命中时随机作答（会降低正确率）",
    ("homework", "delay"): "每份作业之间的等待秒数",
}


def _read_parser(path):
    # strict=False：历史配置若出现重复键，保留最后一个而不是让界面无法打开。
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(path, encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("配置文件不是 UTF-8 编码，请用记事本另存为 UTF-8 后重试。") from exc
    except configparser.Error as exc:
        raise ValueError(f"配置文件格式有误：{exc}") from exc
    return parser


def load(path):
    """读取配置，缺失字段用默认值补齐，返回嵌套的字符串字典。"""
    parser = _read_parser(path)
    config = {section: dict(values) for section, values in DEFAULTS.items()}
    for section, defaults in DEFAULTS.items():
        if not parser.has_section(section):
            continue
        for key in defaults:
            if parser.has_option(section, key):
                config[section][key] = parser.get(section, key).strip()
    for section, defaults in DEFAULTS.items():
        for key in defaults:
            if (section, key) in BOOL_FIELDS:
                config[section][key] = _true(config[section][key])
    return config


def _true(value):
    return "true" if str(value).strip().lower() in {"1", "true", "yes", "y", "on"} else "false"


def from_flat(values):
    """把 GUI 的扁平值转换为嵌套配置。"""
    config = {section: dict(defaults) for section, defaults in DEFAULTS.items()}
    for section, defaults in DEFAULTS.items():
        for key in defaults:
            flat_key = _flat_key(section, key)
            if flat_key in values:
                config[section][key] = str(values[flat_key]).strip()
    return config


def to_flat(config):
    """把嵌套配置转换为 GUI 的扁平值。"""
    values = {}
    for section, defaults in DEFAULTS.items():
        for key in defaults:
            values[_flat_key(section, key)] = config.get(section, {}).get(key, defaults[key])
    return values


def _flat_key(section, key):
    return next(
        (name for name, target in FLAT_MAP.items() if target == (section, key)),
        key,
    )


def save(path, values, check=True, check_ai=True):
    """校验后写出精简配置；未知/历史遗留键不会写入。"""
    config = from_flat(values)
    if check:
        validate(config, check_ai=check_ai)
    path = Path(path)
    text = render(config)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8", newline="\n")
    temp.replace(path)
    return config


SECTION_ORDER = ("common", "tiku", "homework", "notification")


def render(config):
    """生成带简短中文说明的 INI 文本。"""
    lines = [
        "; 学习通单人助手配置（单用户、单档案、无定时任务）",
        "; 密码、Cookie、API Key 均为本机明文保存，请勿分享此文件。",
        "",
    ]
    for section in SECTION_ORDER:
        if section not in DEFAULTS:
            continue
        if section == "notification" and not any(
            config[section].get(key, "").strip() for key in NOTIFICATION_DEFAULTS
        ):
            continue
        lines.append(f"[{section}]")
        for key in DEFAULTS[section]:
            comment = COMMENTS.get((section, key))
            if comment:
                lines.append(f"; {comment}")
            lines.append(f"{key} = {config[section][key]}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def validate(config, check_ai=True):
    """校验运行参数、题库与通知设置；不校验账号是否已填写。"""
    common = config["common"]
    tiku = config["tiku"]
    try:
        jobs = int(common["jobs"])
    except (TypeError, ValueError):
        raise ValueError("章节并发数必须是 1 到 16 之间的整数。") from None
    if not 1 <= jobs <= 16:
        raise ValueError("章节并发数必须是 1 到 16 之间的整数。")
    try:
        speed = float(common["speed"])
    except (TypeError, ValueError):
        raise ValueError("播放速度必须是 1.0 到 2.0 之间的数值。") from None
    if not math.isfinite(speed) or not 1 <= speed <= 2:
        raise ValueError("播放速度必须是 1.0 到 2.0 之间的数值。")
    try:
        retry = float(common["retry_interval"])
    except (TypeError, ValueError):
        raise ValueError("重试间隔必须是大于等于 0 的有限数值。") from None
    if not math.isfinite(retry) or retry < 0:
        raise ValueError("重试间隔必须是大于等于 0 的有限数值。")
    try:
        target = int(common["target_count"])
    except (TypeError, ValueError):
        raise ValueError("目标学习次数必须是大于等于 1 的整数。") from None
    if target < 1:
        raise ValueError("目标学习次数必须是大于等于 1 的整数。")
    if common["video_mode"] not in {"normal", "replay_all"}:
        raise ValueError("视频模式必须是 normal 或 replay_all。")
    if common["notopen_action"] not in {"retry", "continue"}:
        raise ValueError("未开放任务点处理必须是 retry 或 continue。")
    user_agent = common.get("user_agent", "")
    if "\r" in user_agent or "\n" in user_agent or len(user_agent) > 512:
        raise ValueError("User-Agent 不能包含换行，且长度不能超过 512 个字符。")
    for section, defaults in DEFAULTS.items():
        for key in defaults:
            value = str(config[section].get(key, ""))
            if "\n" in value or "\r" in value:
                raise ValueError(f"配置项 {section}.{key} 不能包含换行。")

    if check_ai:
        validate_ai_config(tiku)

    notification = config["notification"]
    provider = notification.get("provider", "").strip()
    if provider and provider not in NOTIFICATION_PROVIDERS:
        raise ValueError("通知提供方必须是 ServerChan、Qmsg、Bark 或 Telegram。")
    url = notification.get("url", "").strip()
    if provider:
        _validate_url(url, "通知 URL", required=True)
    elif url:
        _validate_url(url, "通知 URL", required=True)
    if provider == "Telegram" and not notification.get("tg_chat_id", "").strip():
        raise ValueError("Telegram 通知需要填写 Chat ID。")

    homework = config.get("homework", {})
    try:
        cover_rate = float(homework.get("cover_rate", HOMEWORK_DEFAULTS["cover_rate"]))
    except (TypeError, ValueError):
        raise ValueError("作业最低覆盖率必须是 0 到 1 之间的数值。") from None
    if not math.isfinite(cover_rate) or not 0 <= cover_rate <= 1:
        raise ValueError("作业最低覆盖率必须是 0 到 1 之间的数值。")
    try:
        max_works = int(float(homework.get("max_works", HOMEWORK_DEFAULTS["max_works"])))
    except (TypeError, ValueError):
        raise ValueError("单次作业数量上限必须是 1 到 100 之间的整数。") from None
    if not 1 <= max_works <= 100:
        raise ValueError("单次作业数量上限必须是 1 到 100 之间的整数。")
    try:
        homework_delay = float(homework.get("delay", HOMEWORK_DEFAULTS["delay"]))
    except (TypeError, ValueError):
        raise ValueError("作业间隔必须是大于等于 0 的有限数值。") from None
    if not math.isfinite(homework_delay) or homework_delay < 0:
        raise ValueError("作业间隔必须是大于等于 0 的有限数值。")


def _validate_url(value, label, required=False):
    value = (value or "").strip()
    if not value:
        if required:
            raise ValueError(f"{label}不能为空。")
        return
    try:
        url = urlsplit(value)
        if url.scheme not in {"http", "https"} or not url.hostname:
            raise ValueError
        if url.username or url.password:
            raise ValueError
        url.port
    except ValueError:
        raise ValueError(f"{label}需为完整的 HTTP(S) 地址。") from None
