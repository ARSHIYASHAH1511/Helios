"""Config, task persistence, health state and secret redaction."""
import json
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("HELIOS_CONFIG", ROOT / "helios.config.json"))
DATA = Path(os.environ.get("HELIOS_DATA", ROOT / ".helios"))
TASKS = DATA / "tasks"
HEALTH = DATA / "health.json"
_lock = threading.Lock()

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"(?:AKIA|ASIA)[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{16,}"),
    re.compile(r"(?i)((?:api[_-]?key|secret|token|password|passwd)\s*[:=]\s*['\"]?)[^\s'\"]{6,}"),
]
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def redact(text):
    if not isinstance(text, str):
        return text
    for p in SECRET_PATTERNS:
        text = p.sub(lambda m: (m.group(1) if m.groups() else "") + "[REDACTED]", text)
    return text


def clean(text):
    """Strip terminal control sequences from untrusted agent output, then redact."""
    return redact(_ANSI.sub("", text or ""))


def redact_obj(obj):
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, list):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    return obj


def load_config():
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def _write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(redact_obj(obj), f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)  # atomic: a crash never leaves a half-written task


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def new_task(prompt, opts):
    tid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    task = {"id": tid, "prompt": prompt, "created": now(), "status": "pending", "opts": opts,
            "kind": None, "seats": {}, "health_at_start": {}, "rounds": {}, "events": [],
            "synthesis": None, "pid": None}
    save_task(task)
    return task


def save_task(task):
    with _lock:
        _write_json(TASKS / f"{task['id']}.json", task)


def load_task(tid):
    path = TASKS / f"{tid}.json"
    if not path.exists():
        matches = sorted(TASKS.glob(f"*{tid}*.json"))
        if len(matches) != 1:
            return None
        path = matches[0]
    return _read_json(path, None)


def list_tasks(limit=20):
    files = sorted(TASKS.glob("*.json"), reverse=True)[:limit]
    return [t for t in (_read_json(f, None) for f in files) if t]


def load_health():
    return _read_json(HEALTH, {})


def save_health(h):
    with _lock:
        _write_json(HEALTH, h)
