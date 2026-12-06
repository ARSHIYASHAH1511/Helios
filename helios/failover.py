"""Circuit breakers, bounded retries and capability-matched fallback."""
import threading
import time

from . import store
from .adapters import Result, parse_structured, run_agent

CLOSED, OPEN, HALF_OPEN = "CLOSED", "OPEN", "HALF_OPEN"
_rmw = threading.Lock()  # guards read-modify-write of health.json across worker threads


def _get(h, name):
    return h.setdefault(name, {"state": CLOSED, "failures": 0, "opened_at": 0, "last_error": None,
                               "last_ok": None, "last_probe": None, "probe_ok": None, "half_open_busy": False})


def breaker_allows(name, cfg):
    """CLOSED -> yes. OPEN -> no until recovery_s elapsed, then one HALF_OPEN trial at a time."""
    with _rmw:
        h = store.load_health()
        b = _get(h, name)
        if b["state"] == CLOSED:
            return True
        if b["state"] == OPEN and time.time() - b["opened_at"] >= cfg["breaker"]["recovery_s"]:
            b["state"], b["half_open_busy"] = HALF_OPEN, False
        if b["state"] == HALF_OPEN and not b["half_open_busy"]:
            b["half_open_busy"] = True
            store.save_health(h)
            return True
        store.save_health(h)
        return False


def record(name, cfg, res, probe=False):
    with _rmw:
        h = store.load_health()
        b = _get(h, name)
        b["half_open_busy"] = False
        if probe:
            b["last_probe"], b["probe_ok"] = store.now(), res.ok
        if res.ok:
            b.update(state=CLOSED, failures=0, last_ok=store.now())
        else:
            b["failures"] += 1
            b["last_error"] = {"kind": res.kind, "detail": res.detail[:300], "at": store.now()}
            # permanent errors, a failed half-open trial, or too many in a row -> open
            if not res.transient or b["state"] == HALF_OPEN or b["failures"] >= cfg["breaker"]["failure_threshold"]:
                b.update(state=OPEN, opened_at=time.time())
        store.save_health(h)


def call(name, cfg, prompt, required, repo=None, log=None, cancelled=lambda: False):
    """Call one agent with bounded exponential backoff on transient failures.
    Returns (Result, parsed_obj_or_None, attempts)."""
    acfg = cfg["agents"][name]
    attempts = []
    res = Result(False, kind="circuit_open", detail=f"{name} circuit breaker is open")
    for attempt in range(cfg["max_retries"] + 1):
        if cancelled():
            return Result(False, kind="cancelled", detail="cancelled"), None, attempts
        if not breaker_allows(name, cfg):
            res = Result(False, kind="circuit_open", detail=f"{name} circuit breaker is open")
            attempts.append(res.as_dict())
            break
        raw = run_agent(acfg, prompt, acfg.get("timeout_s", cfg["timeout_s"]), repo)
        res, obj = parse_structured(raw, required)
        record(name, cfg, res)
        attempts.append(res.as_dict())
        if res.ok:
            return res, obj, attempts
        if log:
            log(f"{name} failed ({res.kind}) attempt {attempt + 1}: {res.detail[:120]}")
        if not res.transient:
            break  # never hammer auth/quota/not-installed failures
        if attempt < cfg["max_retries"]:
            delay = min(cfg["backoff_base_s"] * 2 ** attempt, cfg["backoff_max_s"])
            time.sleep(delay)
    return res, None, attempts


def usable(name, cfg):
    a = cfg["agents"].get(name)
    return bool(a and a.get("enabled") and (a.get("billing") != "paid_api" or cfg.get("allow_paid_api")))


def candidates(seat, capability, cfg, exclude=()):
    """The seat's own agent first (it is a panel member, so its perspective is always wanted),
    then fallbacks that are usable and actually have the capability: no silent downgrade."""
    own = [seat] if usable(seat, cfg) and seat not in exclude else []
    return own + [n for n in cfg["agents"][seat].get("fallbacks", []) if n not in exclude and n != seat
                  and usable(n, cfg) and capability in cfg["agents"][n].get("capabilities", [])]


def call_seat(seat, capability, cfg, prompt, required, repo=None, log=None, cancelled=lambda: False):
    """Run a debate seat, failing over to compatible agents. Returns a record for the task file."""
    tried = []
    for name in candidates(seat, capability, cfg):
        res, obj, attempts = call(name, cfg, prompt, required, repo, log, cancelled)
        tried.append({"agent": name, "attempts": attempts})
        if res.ok:
            if name != seat and log:
                log(f"seat {seat} served by fallback {name}")
            return {"ok": True, "seat": seat, "served_by": name, "fallback": name != seat,
                    "data": obj, "tried": tried, "at": store.now()}
        if res.kind == "cancelled":
            break
    return {"ok": False, "seat": seat, "served_by": None, "fallback": False, "data": None,
            "tried": tried, "at": store.now(),
            "error": "no healthy agent with capability '%s' could serve this seat" % capability}
