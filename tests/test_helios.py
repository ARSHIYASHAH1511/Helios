"""Unit tests: failure detection, retries, circuit breakers, failover, debate flow, resume, redaction.
Agents are replaced by tests/stub_agent.py so failures can be injected deterministically."""
import copy
import json
import sys
import time
from pathlib import Path

import pytest

from helios import adapters, failover, store
from helios.engine import Run, classify_task

STUB = str(Path(__file__).with_name("stub_agent.py"))
BASE = json.loads((Path(__file__).resolve().parent.parent / "helios.config.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def tmpdata(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(store, "TASKS", tmp_path / "tasks")
    monkeypatch.setattr(store, "HEALTH", tmp_path / "health.json")
    monkeypatch.setattr(failover.time, "sleep", lambda s: None)  # no real backoff waits
    return tmp_path


def cfg(tmp_path=None, **modes):
    """Config where each agent runs the stub in the given mode (default ok); gemini enabled as subscription."""
    c = copy.deepcopy(BASE)
    c["timeout_s"] = 3
    c["agents"]["gemini"].update(enabled=True, billing="subscription")
    for name, a in c["agents"].items():
        mode = modes.get(name, "ok")
        extra = [str(tmp_path / f"{name}.count")] if mode == "flaky" else []
        a.update(exe=sys.executable, exe_fallbacks=[], input="stdin", args=[STUB, mode] + extra,
                 repo_args=[STUB, mode] + extra)
    return c


def run(c, prompt="Review this architecture", **opts):
    t = store.new_task(prompt, opts)
    Run(t, c, out=lambda m: None).go()
    return store.load_task(t["id"])


def stub(mode):
    return {"exe": sys.executable, "input": "stdin", "args": [STUB, mode]}


@pytest.mark.parametrize("mode,kind,transient", [
    ("crash", "crash", True), ("auth", "auth", False), ("quota", "quota", False),
    ("rate", "rate_limit", True), ("empty", "empty", True), ("timeout", "timeout", True)])
def test_failure_classification(mode, kind, transient):
    r = adapters.run_agent(stub(mode), "hi", timeout=3)
    assert (r.ok, r.kind, r.transient) == (False, kind, transient)


def test_malformed_detected_and_json_extracted():
    r, obj = adapters.parse_structured(adapters.run_agent(stub("malformed"), "hi", 5), ["solution"])
    assert r.kind == "malformed" and obj is None
    r, obj = adapters.parse_structured(adapters.run_agent(stub("ok"), "hi", 5), ["solution"])
    assert r.ok and obj["solution"] == "stub solution"


def test_not_installed():
    r = adapters.run_agent({"exe": "definitely-not-a-real-exe-xyz", "input": "stdin", "args": []}, "hi", 3)
    assert r.kind == "not_installed" and not r.transient


def test_redaction_and_control_chars():
    s = store.clean("key sk-ant-abcdefghijklmnop1234 and AKIAABCDEFGHIJKLMNOP\x1b[31m api_key=supersecret1 \x07")
    assert "sk-ant" not in s and "AKIA" not in s and "supersecret1" not in s and "\x1b" not in s and "\x07" not in s


def test_circuit_breaker_states(tmp_path):
    c = cfg(tmp_path)
    fail = adapters.Result(False, kind="crash", transient=True)
    for _ in range(c["breaker"]["failure_threshold"]):
        failover.record("agy", c, fail)
    assert store.load_health()["agy"]["state"] == "OPEN"
    assert not failover.breaker_allows("agy", c)
    h = store.load_health()
    h["agy"]["opened_at"] = time.time() - c["breaker"]["recovery_s"] - 1
    store.save_health(h)
    assert failover.breaker_allows("agy", c)                 # one HALF_OPEN trial
    assert store.load_health()["agy"]["state"] == "HALF_OPEN"
    assert not failover.breaker_allows("agy", c)             # only one trial at a time
    failover.record("agy", c, fail)                          # failed trial -> OPEN again
    assert store.load_health()["agy"]["state"] == "OPEN"
    h = store.load_health()
    h["agy"]["opened_at"] = 0
    store.save_health(h)
    assert failover.breaker_allows("agy", c)
    failover.record("agy", c, adapters.Result(True))         # recovered -> CLOSED
    assert store.load_health()["agy"]["state"] == "CLOSED"


def test_happy_path_full_debate(tmp_path):
    t = run(cfg(tmp_path))
    assert t["status"] == "done"
    assert set(t["rounds"]) == {"r1", "x1", "v1"}
    assert all(r["ok"] and not r["fallback"] for rnd in t["rounds"].values() for r in rnd.values())
    assert t["synthesis"]["by"] == "claude" and not t["synthesis"]["claude_unavailable"]


def test_gemini_timeout_fails_over_to_agy(tmp_path):
    t = run(cfg(tmp_path, gemini="timeout"), rounds=0)
    g = t["rounds"]["r1"]["gemini"]
    assert g["ok"] and g["served_by"] == "agy" and g["fallback"]
    assert len(g["tried"][0]["attempts"]) == BASE["max_retries"] + 1   # bounded retries on transient
    assert t["status"] == "done"


def test_agy_crash_fails_over_to_kiro(tmp_path):
    t = run(cfg(tmp_path, agy="crash"), rounds=0)
    assert t["rounds"]["r1"]["agy"]["served_by"] == "kiro"


def test_kiro_auth_failure_no_retry_and_breaker_opens(tmp_path):
    t = run(cfg(tmp_path, kiro="auth"), rounds=0)
    k = t["rounds"]["r1"]["kiro"]
    assert k["served_by"] == "claude"
    assert len(k["tried"][0]["attempts"]) == 1                      # permanent: not retried
    assert store.load_health()["kiro"]["state"] == "OPEN"


def test_claude_unavailable_synthesis_disclosed(tmp_path):
    t = run(cfg(tmp_path, claude="quota"), rounds=0)
    assert t["status"] == "done"
    assert t["synthesis"]["by"] == "agy" and t["synthesis"]["claude_unavailable"]
    from helios.__main__ import report
    assert "Claude's final synthesis was unavailable" in report(t)


def test_all_agents_down_then_retry_resumes(tmp_path):
    down = cfg(tmp_path, claude="auth", agy="auth", kiro="auth", gemini="auth")
    t = run(down)
    assert t["status"] == "failed" and "round 1" in t["error"]
    # providers come back; breakers would still be open, so reset health as recovery_s elapsing would
    store.save_health({})
    t["status"] = "pending"
    Run(t, cfg(tmp_path), out=lambda m: None).go()
    t = store.load_task(t["id"])
    assert t["status"] == "done"


def test_retry_only_reruns_failed_seats(tmp_path):
    c = cfg(tmp_path, kiro="auth")
    c["agents"]["kiro"]["fallbacks"] = []          # so the kiro seat really fails
    t = run(c, rounds=0)
    assert not t["rounds"]["r1"]["kiro"]["ok"]
    first_agy = t["rounds"]["r1"]["agy"]["at"]
    assert t["rounds"]["r1"]["agy"]["ok"]
    store.save_health({})
    t["status"] = "pending"
    Run(t, cfg(tmp_path), out=lambda m: None).go()
    t = store.load_task(t["id"])
    assert t["rounds"]["r1"]["agy"]["at"] == first_agy               # untouched
    assert t["rounds"]["r1"]["kiro"]["served_by"] == "kiro"


def test_malformed_then_fallback(tmp_path):
    t = run(cfg(tmp_path, kiro="malformed"), rounds=0)
    assert t["rounds"]["r1"]["kiro"]["served_by"] == "claude"


def test_transient_recovery_on_retry(tmp_path):
    t = run(cfg(tmp_path, agy="flaky"), rounds=0)
    a = t["rounds"]["r1"]["agy"]
    assert a["served_by"] == "agy" and len(a["tried"][0]["attempts"]) == 2
    assert store.load_health()["agy"]["state"] == "CLOSED"


def test_capability_aware_fallback(tmp_path):
    # research task: kiro lacks 'research', so a failing agy seat must skip kiro and land on claude
    c = cfg(tmp_path, agy="auth", gemini="auth")
    t = run(c, "Research the latest frontend framework trends", rounds=0)
    assert t["kind"] == "research"
    assert t["rounds"]["r1"]["agy"]["served_by"] == "claude"
    assert all(x["agent"] != "kiro" for x in t["rounds"]["r1"]["agy"]["tried"])


def test_paid_api_agent_blocked(tmp_path):
    c = cfg(tmp_path)
    c["agents"]["gemini"]["billing"] = "paid_api"
    t = run(c, rounds=0)
    assert "gemini" not in t["seats"]


def test_disabled_gemini_not_seated():
    assert not failover.usable("gemini", BASE)


def test_classifier():
    assert classify_task("Find bugs in this python code") == "code"
    assert classify_task("Research the latest web vulnerabilities") == "security"
    assert classify_task("Compare these three approaches") == "research"
