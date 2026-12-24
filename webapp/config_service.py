import configparser
import io
import json
from copy import deepcopy

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app

from api.ai_setup import apply_answer_selection, effective_answer_config, provider_names
from .db import execute, query_all, query_one, utcnow

DEFAULT_CONFIG = {
    "common": {"use_cookies": False, "username": "", "password": "", "cookies": "", "user_agent": "", "course_list": "", "speed": 1.0,
               "jobs": 1, "video_mode": "normal", "force_video_time": False,
               "notopen_action": "retry", "retry_interval": 3.0,
               "add_learning_count": False, "target_count": 100},
    "tiku": {"provider": "", "service_mode": "", "deepseek_key": "",
             "check_llm_connection": False, "submit": False, "cover_rate": 0.9, "delay": 1.0,
             "tokens": "", "url": "", "endpoint": "", "key": "", "model": "", "http_proxy": "", "ai_vision": False,
             "min_interval_seconds": 3, "likeapi_search": False, "likeapi_vision": True,
             "likeapi_model": "glm-4.5-air", "likeapi_retry": True, "likeapi_retry_times": 3,
             "go_authorization": "", "go_min_interval": 1.0, "go_retry_times": 3, "go_retry_backoff": 1.2,
             "siliconflow_key": "", "siliconflow_model": "deepseek-ai/DeepSeek-R1",
             "siliconflow_endpoint": "https://api.siliconflow.cn/v1/chat/completions",
             "manual_mode_default": "batch", "manual_mode_separator": ";",
             "true_list": "正确,对,√,是", "false_list": "错误,错,×,否,不对,不正确"},
    "notification": {"provider": "", "url": "", "tg_chat_id": ""},
    "homework": {"enabled": True, "submit": False, "cover_rate": 0.9, "max_works": 20,
                 "only_undone": True, "random_fill": False, "delay": 1.0},
    # 优学院：与学习通账号完全独立，站点不同则整套 URL 不同
    "ulearning": {"site": "ulearning", "username": "", "password": "",
                  "anti_detection": False, "full_run": False,
                  "document_min": 180, "document_max": 360,
                  "question_min": 180, "question_max": 360,
                  "content_min": 180, "content_max": 360, "sleep": 1.0},
}
SECRET_FIELDS = {("common", "password"), ("common", "cookies"), ("tiku", "tokens"), ("tiku", "key"),
                 ("tiku", "go_authorization"), ("tiku", "siliconflow_key"), ("tiku", "deepseek_key"),
                 ("notification", "url"), ("notification", "tg_chat_id"), ("ulearning", "password")}
BOOL_FIELDS = {("common", "use_cookies"), ("common", "add_learning_count"), ("common", "force_video_time"),
               ("tiku", "check_llm_connection"), ("tiku", "submit"), ("tiku", "ai_vision"),
               ("tiku", "likeapi_search"), ("tiku", "likeapi_vision"), ("tiku", "likeapi_retry"),
               ("homework", "enabled"), ("homework", "submit"),
               ("homework", "only_undone"), ("homework", "random_fill"),
               ("ulearning", "anti_detection"), ("ulearning", "full_run")}
INT_FIELDS = {("common", "jobs"), ("common", "target_count"), ("tiku", "min_interval_seconds"),
              ("tiku", "likeapi_retry_times"), ("tiku", "go_retry_times"),
              ("homework", "max_works"),
              ("ulearning", "document_min"), ("ulearning", "document_max"),
              ("ulearning", "question_min"), ("ulearning", "question_max"),
              ("ulearning", "content_min"), ("ulearning", "content_max")}
VISIBLE_BOOL_FIELDS = {("common", "use_cookies"), ("common", "add_learning_count"), ("common", "force_video_time"),
                       ("tiku", "check_llm_connection"), ("tiku", "submit"), ("tiku", "ai_vision"),
                       ("homework", "enabled"), ("homework", "submit"),
                       ("homework", "only_undone"), ("homework", "random_fill"),
                       # 优学院的复选框也要能取消：unchecked 时表单里没有该字段
                       ("ulearning", "anti_detection"), ("ulearning", "full_run")}
ULEARNING_SITES = {"ulearning", "dgut"}
"""优学院站点白名单，与 ulearning.service.SITE_CHOICES 保持一致。"""


def _normalize_config(config):
    for section, key in INT_FIELDS:
        if section in config and key in config[section]:
            config[section][key] = int(float(config[section][key]))
    return config


def _fernet():
    return Fernet(current_app.config["DATA_ENCRYPTION_KEY"].encode())


def _decode_config(row):
    config = deepcopy(DEFAULT_CONFIG)
    if not row:
        return config
    try:
        stored = json.loads(_fernet().decrypt(row["encrypted_config"]).decode())
    except (InvalidToken, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError("无法解密用户配置，请检查 CHAOXING_ENCRYPTION_KEY 是否改变") from exc
    if not isinstance(stored, dict):
        # 历史/异常写入可能不是 dict，按空配置处理而不是抛 AttributeError
        stored = {}
    for section, values in stored.items():
        if section in config and isinstance(values, dict):
            config[section].update(values)
    return _normalize_config(config)


def ensure_default_profile(user_id):
    row = query_one("SELECT id,is_active FROM config_profiles WHERE user_id=? AND name='默认配置' ORDER BY id LIMIT 1", (user_id,))
    if row:
        if not row["is_active"] and not query_one("SELECT id FROM config_profiles WHERE user_id=? AND is_active=1", (user_id,)):
            execute("UPDATE config_profiles SET is_active=1 WHERE id=?", (row["id"],))
        return row["id"]
    legacy = query_one("SELECT encrypted_config,updated_at FROM user_configs WHERE user_id=?", (user_id,))
    config = _decode_config(legacy) if legacy else deepcopy(DEFAULT_CONFIG)
    encrypted = _fernet().encrypt(json.dumps(config, ensure_ascii=False).encode())
    now = utcnow()
    cursor = execute("INSERT INTO config_profiles(user_id,name,encrypted_config,created_at,updated_at) VALUES(?,?,?,?,?)",
                     (user_id, "默认配置", encrypted, now, now))
    return cursor.lastrowid


def load_profile(user_id, profile_id=None):
    if profile_id is None:
        ensure_default_profile(user_id)
        row = query_one("SELECT * FROM config_profiles WHERE user_id=? AND is_active=1 ORDER BY id LIMIT 1", (user_id,))
    else:
        row = query_one("SELECT * FROM config_profiles WHERE id=? AND user_id=? AND is_active=1", (profile_id, user_id))
    if not row:
        raise ValueError("配置不存在或已删除")
    return row, _decode_config(row)


def list_profiles(user_id):
    ensure_default_profile(user_id)
    return query_all("SELECT id,name,created_at,updated_at FROM config_profiles WHERE user_id=? AND is_active=1 ORDER BY id", (user_id,))


def save_profile(user_id, profile_id, config):
    row, _ = load_profile(user_id, profile_id)
    config = _normalize_config(deepcopy(config))
    encrypted = _fernet().encrypt(json.dumps(config, ensure_ascii=False).encode())
    execute("UPDATE config_profiles SET encrypted_config=?,updated_at=? WHERE id=? AND user_id=?",
            (encrypted, utcnow(), row["id"], user_id))
    execute("INSERT INTO user_configs(user_id,encrypted_config,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET encrypted_config=excluded.encrypted_config,updated_at=excluded.updated_at",
            (user_id, encrypted, utcnow()))


def load_config(user_id):
    return load_profile(user_id)[1]


def public_config(config):
    data = deepcopy(config)
    for section, key in SECRET_FIELDS:
        data[section][key] = ""
        data[section][f"{key}_configured"] = bool(config[section].get(key))
    return data


def parse_form(form, existing, *, account_only=False):
    config = deepcopy(existing)
    mode = form.get("tiku.service_mode")
    names = ()
    if mode is not None and not account_only:
        tiku = config["tiku"]
        apply_answer_selection(tiku, mode, form.get(f"tiku_{mode}_provider", ""))
        names = provider_names(tiku.get("provider", ""))
    mode_fields = {
        "deepseek_key": mode == "deepseek",
        "key": mode != "deepseek" and "AI" in names,
        "endpoint": mode != "deepseek" and "AI" in names,
        "model": mode != "deepseek" and "AI" in names,
        "http_proxy": mode != "deepseek" and "AI" in names,
        "ai_vision": mode != "deepseek" and "AI" in names,
        "siliconflow_key": mode != "deepseek" and "SiliconFlow" in names,
        "siliconflow_endpoint": mode != "deepseek" and "SiliconFlow" in names,
        "siliconflow_model": mode != "deepseek" and "SiliconFlow" in names,
        "tokens": mode != "deepseek" and bool({"TikuYanxi", "TikuLike"}.intersection(names)),
        "url": mode != "deepseek" and "TikuAdapter" in names,
        "go_authorization": mode != "deepseek" and "TikuGo" in names,
        "check_llm_connection": mode != "bank",
    }
    for section, defaults in DEFAULT_CONFIG.items():
        if account_only and section != "common":
            continue
        for key, default in defaults.items():
            if section == "tiku":
                if key == "service_mode" or (mode is not None and key == "provider"):
                    continue
                if mode is not None and key in mode_fields and not mode_fields[key]:
                    continue
                if mode is None and key == "deepseek_key":
                    continue
            field = f"{section}.{key}"
            if field not in form and (section, key) not in VISIBLE_BOOL_FIELDS:
                continue
            if (section, key) in SECRET_FIELDS and not form.get(field, "").strip():
                continue
            raw = form.get(field, "")
            if (section, key) in BOOL_FIELDS:
                value = field in form
            elif (section, key) in INT_FIELDS:
                value = int(float(raw))
            elif isinstance(default, float):
                value = float(raw)
            else:
                value = raw.strip()
            config[section][key] = value
    validate_config(config, account_only=account_only)
    return _normalize_config(config)


def parse_ulearning_form(form, existing):
    """优学院设置表单：只更新 [ulearning] 段，不影响学习通账号。"""
    config = deepcopy(existing)
    section = config["ulearning"]
    for key, default in DEFAULT_CONFIG["ulearning"].items():
        field = f"ulearning.{key}"
        if field not in form and ("ulearning", key) not in VISIBLE_BOOL_FIELDS:
            continue
        if ("ulearning", key) in SECRET_FIELDS and not form.get(field, "").strip():
            continue
        raw = form.get(field, "")
        if ("ulearning", key) in BOOL_FIELDS:
            value = field in form
        elif ("ulearning", key) in INT_FIELDS:
            value = int(float(raw))
        elif isinstance(default, float):
            value = float(raw)
        else:
            value = raw.strip()
        section[key] = value
    validate_ulearning(section)
    return _normalize_config(config)


def validate_config(config, *, account_only=False):
    common = config["common"]
    if common["use_cookies"] and not common.get("cookies", "").strip():
        raise ValueError("Cookie 登录已启用，请填写 Cookie 字符串")
    if not common["use_cookies"] and (not common["username"] or not common["password"]):
        raise ValueError("账号密码登录时，手机号和密码不能为空")
    if not 1 <= int(common["jobs"]) <= 16:
        raise ValueError("并发章节数必须在 1 到 16 之间")
    if not 1.0 <= float(common["speed"]) <= 2.0:
        raise ValueError("播放速度必须在 1.0 到 2.0 之间")
    if common["video_mode"] not in {"normal", "replay_all"}:
        raise ValueError("视频模式无效")
    if common["notopen_action"] not in {"retry", "continue"}:
        raise ValueError("Web 模式不支持需要终端输入的 ask 选项")
    if account_only:
        return
    tiku = effective_answer_config(config["tiku"])
    if tiku.get("service_mode") == "deepseek" and not tiku["key"]:
        raise ValueError("请填写 DeepSeek API Key")
    if "TikuManual" in provider_names(tiku.get("provider", "")):
        raise ValueError("Web 模式不支持命令行手动题库")
    homework = config.get("homework") or {}
    if "cover_rate" in homework and not 0.0 <= float(homework["cover_rate"]) <= 1.0:
        raise ValueError("作业覆盖率阈值必须在 0 到 1 之间")
    if "max_works" in homework and not 1 <= int(homework["max_works"]) <= 100:
        raise ValueError("单次作业数量上限必须在 1 到 100 之间")
    validate_ulearning(config.get("ulearning") or {})


def validate_ulearning(section, *, require_credentials=False):
    """校验优学院段；只填了站点没填账号时视为未使用，不阻断其它功能。"""
    if not isinstance(section, dict):
        return
    username = str(section.get("username", "") or "").strip()
    password = str(section.get("password", "") or "")
    site = section.get("site") or "ulearning"
    if site not in ULEARNING_SITES:
        raise ValueError("优学院站点无效，请选择优学院主站或东莞理工学院")
    if require_credentials and not (username and password):
        raise ValueError("请先填写优学院账号和密码")
    if not username and not password:
        return
    if not username or not password:
        raise ValueError("优学院账号和密码需要同时填写")
    for kind, label in (("document", "文档"), ("question", "题目"), ("content", "纯文本")):
        try:
            low = int(float(section.get(f"{kind}_min", 0)))
            high = int(float(section.get(f"{kind}_max", 0)))
        except (TypeError, ValueError):
            raise ValueError(f"优学院{label}时长必须填写整数秒") from None
        if low < 0 or high < low or high > 3600:
            raise ValueError(f"优学院{label}时长需满足 0 ≤ 最小值 ≤ 最大值 ≤ 3600")
    try:
        sleep = float(section.get("sleep", 1.0))
    except (TypeError, ValueError):
        raise ValueError("优学院小节冷却必须填写数字秒") from None
    if not 0 <= sleep <= 120:
        raise ValueError("优学院小节冷却需在 0 到 120 秒之间")


def save_config(user_id, config):
    profile_id = ensure_default_profile(user_id)
    save_profile(user_id, profile_id, config)


def write_ini(config, path):
    parser = configparser.ConfigParser(interpolation=None)
    config = _normalize_config(deepcopy(config))
    for section, values in config.items():
        parser[section] = {key: _ini_value(value) for key, value in values.items()}
    with path.open("w", encoding="utf-8") as handle:
        parser.write(handle)


def _ini_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)
