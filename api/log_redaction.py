"""Remove authentication values from diagnostic text before writing it."""
import re

_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_BEARER = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/-]+=*")
_KEY = r"(?:[A-Za-z0-9_]*(?:api[_-]?key|token|password|passwd)|deepseek_key|auth[_-]?key|pwd|secret|authorization|cookie|set-cookie)"
_QUOTED = re.compile(r"(?i)([\"']?\b" + _KEY + r"[\"']?\s*[:=]\s*)([\"'])(.*?)(\2)")
_PLAIN = re.compile(r"(?i)(\b" + _KEY + r"\s*[:=]\s*)(?![\"'])[A-Za-z0-9._~+/%=-]{4,}")
_COOKIE_HEADER = re.compile(r"(?im)^(\s*(?:set-cookie|cookie)\s*:\s*).+$")


def redact_text(text):
    text = _COOKIE_HEADER.sub(r"\1[REDACTED]", text)
    text = _QUOTED.sub(lambda m: m[1] + m[2] + "[REDACTED]" + m[4], text)
    text = _BEARER.sub(r"\1[REDACTED]", text)
    text = _PLAIN.sub(r"\1[REDACTED]", text)
    return _JWT.sub("[REDACTED]", text)


def redact_value(value):
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if re.fullmatch(_KEY, str(key), re.I) else redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_value(item) for item in value]
    return value


def redact_record(record):
    record["message"] = redact_text(record["message"])
    record["extra"] = redact_value(record["extra"])
