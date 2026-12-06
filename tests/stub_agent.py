"""Failure-injection stub for unit tests ONLY. Real agents are exercised by tests/integration.py.
usage: stub_agent.py <mode> [counter_file]
modes: ok | crash | timeout | auth | quota | rate | empty | malformed | flaky (fails once, then ok)"""
import json
import sys
import time

KEYS = ["solution", "reasoning", "evidence", "assumptions", "risks", "limitations", "confidence", "open_questions",
        "critiques", "changes", "accepted", "rejected", "still_disagree", "recommendation", "agreements",
        "disagreements", "rejected_claims", "evidence_assessment", "feasibility", "unresolved", "ok"]

mode = sys.argv[1]
prompt = sys.stdin.read()
if mode == "flaky":
    path = sys.argv[2]
    try:
        n = int(open(path).read())
    except (FileNotFoundError, ValueError):
        n = 0
    open(path, "w").write(str(n + 1))
    mode = "crash" if n == 0 else "ok"
if mode == "crash":
    sys.exit(3)
if mode == "timeout":
    time.sleep(30)
if mode == "auth":
    print("Error: not logged in. Please log in.", file=sys.stderr)
    sys.exit(1)
if mode == "quota":
    print("Error: weekly limit reached", file=sys.stderr)
    sys.exit(1)
if mode == "rate":
    print("429 Too Many Requests", file=sys.stderr)
    sys.exit(1)
if mode == "empty":
    sys.exit(0)
if mode == "malformed":
    print("Sure! Here is my answer, no JSON though.")
    sys.exit(0)
obj = {k: [] for k in KEYS}
obj.update(solution="stub solution", confidence=0.5, recommendation="stub recommendation", ok=True)
print("Here you go:\n```json\n" + json.dumps(obj) + "\n```")
