"""Run one agent CLI headlessly, classify failures, parse structured JSON output."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .store import clean

# (kind, transient?, pattern) checked in order against stderr+stdout of a failed run.
FAILURE_RULES = [
    ("quota", False, r"quota|usage limit|limit reached|out of credits|insufficient credits|weekly limit"),
    ("rate_limit", True, r"rate.?limit|\b429\b|too many requests|resource_exhausted|overloaded"),
    ("auth", False, r"not logged in|log ?in required|please (?:log|sign) ?in|unauthori[sz]ed|\b401\b|\b403\b"
                    r"|authentication|credentials? (?:expired|invalid)|token (?:expired|invalid)|no longer supported"),
    ("api_unavailable", True, r"\b50[234]\b|service unavailable|econnrefused|enotfound|econnreset|network error"
                              r"|connection (?:refused|reset|error)|timed out connecting|getaddrinfo"),
]
WIN_ARG_LIMIT = 30000  # CreateProcess caps the command line at 32767 chars


class Result:
    def __init__(self, ok, text="", kind=None, transient=False, detail="", seconds=0.0):
        self.ok, self.text, self.kind, self.transient = ok, text, kind, transient
        self.detail, self.seconds = detail, seconds

    def as_dict(self):
        return {"ok": self.ok, "kind": self.kind, "transient": self.transient,
                "detail": self.detail[:500], "seconds": round(self.seconds, 1)}


def resolve_exe(cfg):
    for cand in [cfg["exe"]] + cfg.get("exe_fallbacks", []):
        cand = os.path.expandvars(cand)
        found = shutil.which(cand) or (cand if Path(cand).is_file() else None)
        if found:
            return found
    return None


def build_argv(cfg, prompt, repo):
    exe = resolve_exe(cfg)
    if not exe:
        return None
    args = cfg["repo_args"] if repo else cfg["args"]
    argv = [exe] + [a for a in args]
    if exe.lower().endswith(".ps1"):
        argv = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"] + argv
    if cfg.get("input") == "arg":
        argv.append(prompt)
    return argv


def kill_tree(proc):
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()


def classify(rc, out, err):
    blob = f"{err}\n{out}".lower()
    for kind, transient, pat in FAILURE_RULES:
        if re.search(pat, blob):
            return kind, transient
    return "crash", True


def child_env():
    # Strip herdr/hc pane ids so headless agents don't report status as the user's pane,
    # and drop anything that looks like a secret we were not asked to forward.
    return {k: v for k, v in os.environ.items()
            if not k.startswith(("HERDR_", "HC_")) and k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}


def run_agent(cfg, prompt, timeout, repo=None):
    t0 = time.time()
    argv = build_argv(cfg, prompt, repo)
    if argv is None:
        return Result(False, kind="not_installed", detail=f"{cfg['exe']} not found on PATH")
    if cfg.get("input") == "arg" and len(" ".join(argv)) > WIN_ARG_LIMIT:
        return Result(False, kind="prompt_too_long", detail="prompt exceeds Windows command-line limit")
    cwd = repo or tempfile.mkdtemp(prefix="helios-")  # no repo access unless explicitly granted
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=child_env(), text=True, encoding="utf-8", errors="replace",
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    except OSError as e:
        return Result(False, kind="not_installed", detail=str(e), seconds=time.time() - t0)
    try:
        out, err = proc.communicate(prompt if cfg.get("input") == "stdin" else "", timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        proc.communicate()
        return Result(False, kind="timeout", transient=True, detail=f"no reply in {timeout}s", seconds=time.time() - t0)
    secs = time.time() - t0
    out, err = clean(out), clean(err)
    if proc.returncode != 0:
        kind, transient = classify(proc.returncode, out, err)
        return Result(False, kind=kind, transient=transient,
                      detail=f"exit {proc.returncode}: {(err or out).strip()[-400:]}", seconds=secs)
    if not out.strip():
        return Result(False, kind="empty", transient=True, detail="empty response", seconds=secs)
    return Result(True, text=out, seconds=secs)


def extract_json(text):
    """Return the last top-level JSON object in text (agents often wrap it in prose or fences)."""
    dec = json.JSONDecoder()
    best = None
    i = text.find("{")
    while i != -1:
        try:
            obj, end = dec.raw_decode(text, i)
            if isinstance(obj, dict):
                best = obj
            i = text.find("{", end)
        except json.JSONDecodeError:
            i = text.find("{", i + 1)
    return best


def parse_structured(res, required):
    """Turn a successful raw run into a validated dict, or a 'malformed' failure."""
    if not res.ok:
        return res, None
    obj = extract_json(res.text)
    missing = [k for k in required if obj is None or k not in obj]
    if missing:
        return Result(False, kind="malformed", transient=True,
                      detail=f"missing keys {missing}; got: {res.text.strip()[:200]}", seconds=res.seconds), None
    return res, obj
