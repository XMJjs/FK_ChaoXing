"""Remove authentication values from diagnostic text before writing it."""
import re
from pathlib import Path

_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_BEARER = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/-]+=*")
_KEY = r"(?:[A-Za-z0-9_]*(?:api[_-]?key|token|password|passwd)|deepseek_key|auth[_-]?key|pwd|secret|authorization|cookie|set-cookie|enc|openc)"
_QUOTED = re.compile(r"(?i)([\"']?\b" + _KEY + r"[\"']?\s*[:=]\s*)([\"'])(.*?)(\2)")
_PLAIN = re.compile(r"(?i)(\b" + _KEY + r"\s*[:=]\s*)(?![\"'\[])[^\s\"'&,;<>{}\[\]]+")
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


def normalize_log(text):
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line for line in redact_text(text).split("\n") if (not line or line.strip())
                     and not re.search(r"\d+%\|.*\|\s*[\d:]+/[\d:]+", line))


def read_log_tail(path, limit=65536):
    if not path:
        return ""
    with Path(path).open("rb") as source:
        size = source.seek(0, 2)
        source.seek(max(0, size - limit))
        data = source.read(limit)
    if size > limit:
        data = data.partition(b"\n")[2]
    return normalize_log(data.decode("utf-8", errors="replace"))
