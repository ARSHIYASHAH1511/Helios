# Helios

Helios gives one PowerShell command, `helios "task"`, that hands a task to several AI coding agents. Each agent
answers on its own, then they critique each other, revise, and Claude writes a final report that keeps any
disagreements visible. Agents that fail are retried or replaced automatically.

Agents today: **Claude Code**, **Antigravity CLI (agy)** and **Kiro CLI**. Gemini CLI is wired in but disabled (see
Limitations).

## Install

Requires Windows 11, Python 3.12+, and the agent CLIs logged in (`claude`, `agy`, `kiro-cli login`).

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1   # adds one line to your PowerShell profile
helios health                                                   # real probe of each agent
helios workspace                                                # create/restore the Herdr "Helios" workspace
```

Then type `herdr`: the **Helios** workspace has the `helios-shell` pane (type commands here) plus one pane per
agent (`claude-orchestrator`, `antigravity-worker`, `kiro-agent`) for watching or talking to an agent directly.

## Usage

```powershell
helios "Review my application architecture"
helios "Compare these three approaches" --rounds 2      # more cross-exam/revision cycles (capped by config)
helios "Find security weaknesses" --repo C:\code\app     # agents may READ that folder (asks you first)
helios "..." --agents claude,kiro                        # limit the panel
helios status | agents | health | history | config
helios show <task-id>      # full report of a past task
helios retry <task-id>     # resume a failed/cancelled task; finished seats are not re-run
helios cancel <task-id>    # stop a running task (or press Ctrl+C)
```

A task takes 3-8 minutes with three agents (10 agent calls with the default one debate cycle).

## How it works

```
Round 1  independent analysis   each agent answers alone (solution, reasoning, evidence, assumptions,
                                risks, limitations, confidence, open questions) as JSON
Round 2  cross-examination      each agent critiques the OTHER proposals and says why
Round 3  revision               each agent revises: changes, accepted and rejected criticism, still disagrees
  (rounds 2-3 repeat --rounds times, max max_debate_rounds)
Final    synthesis              Claude compares the positions, rejects unsupported claims, and keeps disagreements
```

| File | Job |
|---|---|
| `helios/adapters.py` | run a CLI headlessly, classify failures, extract and validate JSON |
| `helios/failover.py` | bounded retries, circuit breakers, capability-matched fallback |
| `helios/engine.py` | the debate rounds and prompts |
| `helios/store.py` | config, task files, health state, secret redaction |
| `helios/__main__.py` | the CLI and terminal dashboard |
| `scripts/workspace.ps1` | idempotent Herdr workspace create/restore |
| `scripts/helios.ps1`, `scripts/install.ps1` | the `helios` PowerShell command and profile hook |

Agents run **headless** (`claude -p`, `agy -p`, `kiro-cli chat --no-interactive`). The debate does not type into the
Herdr panes, because scraping text off a terminal screen can't reliably give back JSON or show whether a call failed.

### Failover

| Failure | Detected by | Handling |
|---|---|---|
| timeout, crash, empty reply, malformed JSON, rate limit, API unavailable | timer, exit code, output check, error text | retried with backoff (`backoff_base_s * 2^n`, capped), then fallback |
| login expired, quota used up, client unsupported, CLI missing | error text / launch error | **not retried**; circuit opens at once; fallback |

Each agent has a circuit breaker: CLOSED (healthy), OPEN (skipped until `recovery_s` passes), HALF-OPEN (a single
trial call). Fallback order per seat is set in the config (`fallbacks`). A fallback agent is used only if it has the
task's capability (`code`, `security`, `architecture`, `research`, `analysis`), so a research seat never goes to Kiro.
Every fallback is recorded in the report. If Claude can't do the synthesis, agy (then Kiro) writes it, and the report
says **Claude's final synthesis was unavailable**. If every agent fails, the task is saved as `failed` and
`helios retry` continues it later.

## Configuration (`helios.config.json`)

`debate_rounds`, `max_debate_rounds`, `timeout_s` (per agent: `agents.<name>.timeout_s`), `max_retries`,
`backoff_base_s`, `backoff_max_s`, `max_concurrent`, `breaker.failure_threshold`, `breaker.recovery_s`,
`allow_paid_api`, `seats`, `synthesis_order`, and per agent: `enabled`, `billing`, `role`, `capabilities`,
`fallbacks`, `exe`, `input` (`stdin`/`arg`), `args`, `repo_args`.

**Adding an agent** (for example, Gemini once it has an API key): set `enabled: true`, run `helios health`. If billing
is `paid_api` you must also set `allow_paid_api: true` yourself.

## Security

- Agents are read-only: Claude gets no tools (`--tools ""`), agy runs `--mode plan`, Kiro trusts no tools.
- By default each call runs in an empty temporary folder, so **no repository content leaves your machine** unless you
  pass `--repo` and answer `y`.
- Other agents' output is wrapped as untrusted data in prompts, terminal control characters are stripped, and
  Helios never runs commands an agent suggests.
- Secrets (API keys, tokens, private keys, passwords) are redacted from everything saved or printed.
- Task data lives in `.helios/` (gitignored). Helios never commits, pushes or merges.
- Paid-API agents are refused unless `allow_paid_api` is true.

## Tests

```powershell
python -m pytest -q          # 23 unit tests; failures are injected with tests/stub_agent.py
helios health                # real integration probe of every enabled agent
```

## Troubleshooting

- **Agent UNHEALTHY / circuit OPEN**: `helios status` shows the last error. Fix it (for example `kiro-cli login`),
  then `helios health` closes the breaker.
- **antigravity-worker pane shows "blocked"**: agy is asking whether to trust the folder. Answer it in the pane.
- **`kiro-cli` not found in a Herdr pane**: the Herdr server was started before the install. `helios workspace`
  refreshes PATH in the pane, or restart Herdr.
- **Quotes inside a task** are mangled by Windows PowerShell 5.1 when passed to Python. Use single quotes or avoid
  inner double quotes.

## Limitations

- **Gemini CLI is disabled.** Google ended Gemini CLI access for personal Google accounts, including Gemini Pro (the
  CLI reports "This client is no longer supported for Gemini Code Assist for individuals"). It now needs a
  `GEMINI_API_KEY`, which is billed per use.
- agy cannot read the prompt from stdin, so it gets the prompt as an argument. Each embedded position is cut to 6,000
  characters to stay under the Windows command-line limit.
- The task-type classifier is keyword-based.
- Claude Code calls count against your Claude plan; agy against its weekly quota (`agy usage`); Kiro against its
  credits.
- Conductor is separate and unchanged. Helios does not use OpenCode.
