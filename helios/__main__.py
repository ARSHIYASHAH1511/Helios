"""helios command line: helios "task" | help | status | agents | health | history | show | retry | cancel | config"""
import argparse
import ctypes
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import store
from .adapters import parse_structured, resolve_exe, run_agent
from .engine import Run
from .failover import record, usable

HELP = """HELIOS - multi-agent debate command centre

  helios "your task"            run a debate (independent -> cross-exam -> revision -> synthesis)
      --rounds N                cross-exam+revision cycles (default from config, capped)
      --agents a,b              limit the panel to these seats
      --repo PATH               let agents READ files under PATH (asks first: content goes to providers)
  helios status                 dashboard
  helios agents                 configured agents, capabilities, fallbacks
  helios health                 real probe of every enabled agent (sends one tiny prompt each)
  helios history [N]            recent tasks
  helios show <task-id>         full report of a past task
  helios retry <task-id>        resume a failed/cancelled task from where it stopped
  helios cancel <task-id>       stop a running task
  helios config                 show the config file and its path
  helios workspace              create/restore the Herdr 'Helios' workspace
"""

G, Y, R, D, B, X = "\033[32m", "\033[33m", "\033[31m", "\033[2m", "\033[1m", "\033[0m"


def pid_alive(pid):
    if not pid:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(h)
    return code.value == 259  # STILL_ACTIVE


def agent_label(name, cfg, h):
    a = cfg["agents"][name]
    b = h.get(name, {})
    if not a.get("enabled"):
        return f"{D}DISABLED{X}", a.get("disabled_reason", "")
    if a.get("billing") == "paid_api" and not cfg.get("allow_paid_api"):
        return f"{D}BLOCKED{X}", "paid API not approved (allow_paid_api=false)"
    err = (b.get("last_error") or {})
    if b.get("state") == "OPEN":
        return f"{R}UNHEALTHY{X}", f"circuit OPEN ({err.get('kind')}: {err.get('detail', '')[:60]})"
    if b.get("state") == "HALF_OPEN":
        return f"{Y}RECOVERING{X}", "circuit HALF-OPEN"
    if b.get("probe_ok") and b.get("last_ok"):
        return f"{G}HEALTHY{X}", f"last success {b['last_ok']}"
    if b.get("probe_ok") is False:
        return f"{R}UNHEALTHY{X}", f"last probe failed ({err.get('kind')})"
    return f"{Y}UNVERIFIED{X}", "run 'helios health'"


def herdr_workspace():
    try:
        out = subprocess.run(["herdr", "workspace", "list"], capture_output=True, text=True, timeout=10).stdout
        ws = json.loads(out)["result"]["workspaces"]
        hit = [w for w in ws if w.get("label") == "Helios"]
        return (f"{G}ONLINE{X}", f"{hit[0]['pane_count']} panes") if hit else (f"{Y}MISSING{X}", "run 'helios workspace'")
    except Exception as e:  # herdr not running or not installed
        return f"{R}UNAVAILABLE{X}", type(e).__name__


def cmd_status(cfg):
    h = store.load_health()
    tasks = store.list_tasks(50)
    live = [t for t in tasks if t["status"] == "running" and pid_alive(t.get("pid"))]
    active = [n for n in cfg["agents"] if usable(n, cfg) and h.get(n, {}).get("state", "CLOSED") != "OPEN"]
    ws, wsd = herdr_workspace()
    print(f"\n{B}HELIOS: ONLINE{X}            {D}{store.DATA}{X}")
    print(f"HERDR WORKSPACE: {ws}  {D}{wsd}{X}\n")
    for n in cfg["agents"]:
        lab, why = agent_label(n, cfg, h)
        print(f"  {n.upper():<12} {lab:<20} {D}{why}{X}")
    debate = f"{G}READY{X}" if len(active) >= 2 else (f"{Y}DEGRADED (1 agent){X}" if active else f"{R}DOWN{X}")
    fo = f"{G}READY{X}" if len(active) >= 2 else f"{Y}LIMITED{X}"
    cond = Path.home() / ".claude" / "skills" / "conductor" / "SKILL.md"
    print(f"\n  DEBATE ENGINE   {debate}")
    print(f"  FAILOVER ENGINE {fo}")
    print(f"  CONDUCTOR       {G + 'INSTALLED' + X if cond.exists() else R + 'MISSING' + X} {D}(separate; used for coding jobs){X}")
    if live:
        t = live[0]
        ok = sum(1 for r in t["rounds"].values() for x in r.values() if x.get("ok"))
        bad = sum(1 for r in t["rounds"].values() for x in r.values() if not x.get("ok"))
        retries = sum(max(0, len(a["attempts"]) - 1) for r in t["rounds"].values() for x in r.values() for a in x.get("tried", []))
        fb = sorted({x["served_by"] for r in t["rounds"].values() for x in r.values() if x.get("fallback")})
        print(f"\n  CURRENT TASK    {t['id']}  {t['prompt'][:50]!r}")
        print(f"  ROUND           {t.get('current')}   ok={ok} failed={bad} retries={retries} fallback={','.join(fb) or '-'}")
    else:
        print("\n  CURRENT TASK    none")
    last = next((t for t in tasks if t["status"] == "done"), None)
    print(f"  LAST SUCCESS    {last['created'] + '  ' + last['id'] if last else '-'}")
    print(f"\n{B}Recent tasks{X}")
    cmd_history(5)
    print()


def cmd_history(n=10):
    for t in store.list_tasks(n):
        col = {"done": G, "failed": R, "running": Y, "cancelled": D}.get(t["status"], "")
        by = (t.get("synthesis") or {}).get("by") or "-"
        print(f"  {t['id']}  {col}{t['status']:<9}{X} synth={by:<7} {t['prompt'][:60]!r}")


def cmd_agents(cfg):
    h = store.load_health()
    for n, a in cfg["agents"].items():
        lab, _ = agent_label(n, cfg, h)
        exe = resolve_exe(a) or "NOT FOUND"
        print(f"{B}{n}{X}  {lab}  role: {a.get('role')}\n  exe: {exe}\n  capabilities: {', '.join(a['capabilities'])}"
              f"\n  fallbacks: {' -> '.join(a.get('fallbacks', [])) or '-'}   billing: {a.get('billing')}\n")


def probe(name, cfg):
    a = cfg["agents"][name]
    raw = run_agent(a, 'Health check. Reply with exactly this JSON and nothing else: {"ok": true}',
                    min(a.get("timeout_s", cfg["timeout_s"]), 180))
    res, _ = parse_structured(raw, ["ok"])
    record(name, cfg, res, probe=True)
    return name, res


def cmd_health(cfg):
    names = [n for n in cfg["agents"] if usable(n, cfg)]
    print(f"Probing {', '.join(names)} with one real prompt each...")
    with ThreadPoolExecutor(max_workers=len(names) or 1) as ex:
        for name, res in ex.map(lambda n: probe(n, cfg), names):
            print(f"  {name.upper():<12} " + (f"{G}HEALTHY{X} {res.seconds:.0f}s" if res.ok
                                             else f"{R}FAILED{X} {res.kind}: {res.detail[:120]}"))
    for n in cfg["agents"]:
        if not usable(n, cfg):
            print(f"  {n.upper():<12} {D}not probed ({agent_label(n, cfg, {})[1] or 'disabled'}){X}")


def _lst(v):
    if isinstance(v, list):
        return "\n".join(f"  - {x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)}" for x in v) or "  - none"
    return f"  {v}"


def report(t):
    s = t.get("synthesis") or {}
    d = s.get("data") or {}
    lines = [f"# HELIOS report {t['id']}", f"Task: {t['prompt']}", f"Status: {t['status']}   kind: {t.get('kind')}",
             f"Panel: {', '.join(t['seats'])}"]
    if s.get("claude_unavailable") and s.get("by"):
        lines.append(f"\n**NOTE: Claude's final synthesis was unavailable. This synthesis was produced by {s['by']}.**")
    fallbacks = [f"{k}: seat {seat} answered by {r['served_by']}" for k, rnd in t["rounds"].items()
                 for seat, r in rnd.items() if r.get("fallback")]
    failures = [f"{k}: seat {seat} failed - {r.get('error')}" for k, rnd in t["rounds"].items()
                for seat, r in rnd.items() if not r.get("ok")]
    if d:
        lines += ["\n## Recommendation", str(d.get("recommendation", "")), f"\nConfidence: {d.get('confidence')}",
                  "\n## Agreements", _lst(d.get("agreements")), "\n## Disagreements (not resolved by force)"]
        for dis in d.get("disagreements") or []:
            if isinstance(dis, dict):
                lines.append(f"- **{dis.get('topic')}**")
                for seat, p in (dis.get("positions") or {}).items():
                    lines.append(f"    - {seat}: {p}")
                lines.append(f"    - assessment: {dis.get('assessment')}")
            else:
                lines.append(f"- {dis}")
        lines += ["\n## Rejected claims", _lst(d.get("rejected_claims")), "\n## Unresolved", _lst(d.get("unresolved")),
                  "\n## Evidence assessment", _lst(d.get("evidence_assessment")), "\n## Feasibility", _lst(d.get("feasibility"))]
    for seat, p in (s.get("positions") or {}).items():
        lines.append(f"\n### Final position: {seat} (confidence {p.get('confidence')})\n{_lst(p.get('solution'))}")
    if fallbacks:
        lines += ["\n## Fallbacks used", _lst(fallbacks)]
    if failures or t.get("error"):
        lines += ["\n## Failures", _lst(failures + ([t["error"]] if t.get("error") else []))]
    return store.redact("\n".join(lines))


def save_report(t):
    p = store.DATA / "reports" / f"{t['id']}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(report(t), encoding="utf-8")
    return p


def execute(t, cfg):
    t["pid"] = os.getpid()
    store.save_task(t)
    try:
        Run(t, cfg).go()
    except KeyboardInterrupt:
        t["status"] = "cancelled"
        store.save_task(t)
        print(f"\n{Y}cancelled; resume with: helios retry {t['id']}{X}")
        return 130
    t = store.load_task(t["id"])
    path = save_report(t)
    print("\n" + report(t) + f"\n\n{D}saved: {path}{X}")
    return 0 if t["status"] == "done" else 1


def confirm_repo(repo):
    print(f"{Y}--repo gives agents READ access to {repo}. File contents will be sent to Anthropic (Claude), "
          f"Google (Antigravity) and AWS (Kiro).{X}")
    return input("Allow? [y/N] ").strip().lower() == "y"


def main(argv=None):
    if os.name == "nt":
        os.system("")  # enable ANSI colours in the Windows console
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    argv = sys.argv[1:] if argv is None else argv
    cfg = store.load_config()
    cmd = argv[0] if argv else "help"
    rest = argv[1:]
    if cmd in ("help", "-h", "--help"):
        print(HELP)
    elif cmd == "status":
        cmd_status(cfg)
    elif cmd == "agents":
        cmd_agents(cfg)
    elif cmd == "health":
        cmd_health(cfg)
    elif cmd == "history":
        cmd_history(int(rest[0]) if rest else 10)
    elif cmd == "config":
        print(f"{store.CONFIG_PATH}\n{store.CONFIG_PATH.read_text(encoding='utf-8')}")
    elif cmd == "workspace":
        ps = store.ROOT / "scripts" / "workspace.ps1"
        return subprocess.call(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps)])
    elif cmd in ("show", "retry", "cancel"):
        t = store.load_task(rest[0]) if rest else None
        if not t:
            print(f"{R}task not found{X}")
            return 2
        if cmd == "show":
            print(report(t))
        elif cmd == "cancel":
            if t["status"] != "running":
                print(f"task is {t['status']}, not running")
                return 1
            t["status"] = "cancelled"
            store.save_task(t)
            if pid_alive(t.get("pid")) and t["pid"] != os.getpid():
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(t["pid"])], capture_output=True)
            print(f"cancelled {t['id']} (resume with: helios retry {t['id']})")
        else:
            if t["status"] == "running" and pid_alive(t.get("pid")):
                print(f"{R}task is still running (pid {t['pid']}){X}")
                return 1
            if t["status"] == "done":
                print("task already done; showing report")
                print(report(t))
                return 0
            t["status"] = "pending"
            return execute(t, cfg)
    else:
        ap = argparse.ArgumentParser(prog="helios", add_help=False)
        ap.add_argument("task", nargs="+")
        ap.add_argument("--rounds", type=int)
        ap.add_argument("--agents")
        ap.add_argument("--repo")
        a = ap.parse_args(argv)
        opts = {}
        if a.rounds is not None:
            opts["rounds"] = a.rounds
        if a.agents:
            opts["agents"] = [x.strip() for x in a.agents.split(",") if x.strip() in cfg["agents"]]
        if a.repo:
            repo = str(Path(a.repo).resolve())
            if not Path(repo).is_dir() or not confirm_repo(repo):
                print("repo access not granted; aborting")
                return 1
            opts["repo"] = repo
        return execute(store.new_task(" ".join(a.task), opts), cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
