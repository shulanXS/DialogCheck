# DialogCheck

A telecom support agent that guides a customer through restoring mobile data. The account and handset run in a local [τ²-bench](https://github.com/sierra-research/tau2-bench) simulator. DeepSeek chooses a diagnostic tool when several next steps are plausible. The customer operates the phone. A fresh page loading with Wi-Fi off is the customer observation that can close a case.

## Run a case

Use Linux or WSL, Python 3.12 and uv (tested with 0.12.5). Run these commands from the repository root. The first install downloads packages from PyPI and the locked τ²-bench revision from GitHub.

```bash
uv sync --frozen --python 3.12
uv run --frozen dialogcheck demo --case home-data --policy rules
```

Type `pause` at a question. The program prints the case ID. `uv run --frozen dialogcheck resume CASE_ID` opens the same case in a new process. `uv run --frozen dialogcheck show CASE_ID` displays the pending question, history and handoff. The default SQLite file is `runs/cases.sqlite`.

For a live diagnostic decision, set `DIALOGCHECK_ENV_FILE` to the absolute path of your private dotenv file. It accepts `MODEL_API_KEY`, `MODEL_NAME` (default `deepseek-flash`) and `MODEL_BASE_URL` (default `https://api.deepseek.com/v1`). You can also supply `DEEPSEEK_API_KEY` through the environment. Public observations from the simulated case go to the configured DeepSeek model. The CLI validates each tool name and its arguments before applying a decision. [DeepSeek tool calling](https://api-docs.deepseek.com/guides/tool_calls/)

```bash
uv run --frozen dialogcheck demo --case s01 --scripted
uv run --frozen dialogcheck demo --case s02 --scripted
```

The two cases have the same opening and different carrier facts. For a message-driven client, `reply CASE_ID --question QUESTION_ID --message-id MESSAGE_ID --result restored --text yes` answers a pending Wi-Fi-off retest. The host can simulate an intervening carrier change with `carrier-event CASE_ID --event-id EVENT_ID --line-roaming off`. A delayed confirmation of the earlier revision triggers a new check.

## How a decision reaches the customer

| Component | Responsibility |
| --- | --- |
| [Policy](dialogcheck/policy.py) | Rules handle clear steps and consent. Under uncertainty the model picks an allowed handset question or a case-scoped, read-only carrier lookup. Each case has at most eight customer replies and four model decisions by default. The trace records the choice, available tools and reported token usage. |
| [Runtime](dialogcheck/runtime.py) | Issues one question at a time, ties replies to the pending question, reserves a turn for verification and stops on confirmation, handoff or provider failure. The host performs authorized carrier changes. |
| [Storage](dialogcheck/storage.py) | SQLite checkpoints the workflow and simulator. Message IDs deduplicate customer replies. The local receiver commits side effects with operation IDs and returns its saved receipt on retry. |
| [Evaluation](dialogcheck/evaluation.py) | Matches the same tickets across policies. A separate grader checks cellular connectivity, Wi-Fi state, billing and handoff delivery. Offline replay reconstructs the environment and verifies the state and outcome of every trajectory. |

## Reproduce

Run the offline checks without credentials. The unit suite skips one opt-in API test. Replay reads only the checked-in decisions and runs the simulator against them.

```bash
set -e
uv run --frozen python -m unittest discover -s tests -q
for suite in sources takeover-8 takeover-4 holdout dialogue; do
  uv run --frozen dialogcheck replay "evidence/${suite}.jsonl"
done
```

With the DeepSeek credentials configured, run the live resume test and collect fresh measurements. The five experiments make billed API calls. Run them sequentially. For a fresh sample, choose unused output paths. An interrupted evaluation can resume in place when its recorded build, preflight backend and configuration still match.

```bash
DIALOGCHECK_LIVE=1 uv run --frozen python -m unittest discover -s tests -p test_live_resume.py -q
uv run --frozen dialogcheck eval --suite sources --repeats 3 --out runs/sources.jsonl
uv run --frozen dialogcheck eval --suite takeover --max-replies 8 --repeats 3 --out runs/takeover-8.jsonl
uv run --frozen dialogcheck eval --suite takeover --max-replies 4 --repeats 3 --out runs/takeover-4.jsonl
uv run --frozen dialogcheck eval --suite holdout --repeats 3 --out runs/holdout.jsonl
uv run --frozen dialogcheck eval --suite dialogue --repeats 3 --out runs/dialogue.jsonl
uv run --frozen python -m dialogcheck.bench --out runs/reliability.json
```

Each report identifies the source build, model name and server fingerprint observed by the preflight request. The trial field `seed` indexes repetitions and rotates policy order. DeepSeek receives independent requests at temperature zero, without a provider seed. Replaying a saved trajectory checks exact decisions and state. Fresh API calls can produce different choices, usage and latency.

## Acceptance evidence

The committed DeepSeek run contains 640 simulated sessions. The table counts verified recoveries on the first repetition, once per repairable ticket per arm. The session column includes every arm, control and repetition. The source-selection suite also includes a fourth policy that always reads a missing carrier snapshot.

| Suite | Rules | Single extraction | Hybrid | Sessions |
| --- | ---: | ---: | ---: | ---: |
| [Evidence source selection](evidence/sources.jsonl) | 6/6 | 6/6 | 6/6 | 80 |
| [Takeover, eight replies](evidence/takeover-8.jsonl) | 21/21 | 21/21 | 21/21 | 168 |
| [Takeover, four replies](evidence/takeover-4.jsonl) | 15/21 | 18/21 | 17/21 | 168 |
| [Telecom regression](evidence/holdout.jsonl) | 16/16 | 16/16 | 16/16 | 168 |
| [Clarification](evidence/dialogue.jsonl) | 6/6 | 6/6 | 6/6 | 56 |

With an eight-reply ceiling, all three policies recovered all 21 repairable takeover tickets. With four replies, the hybrid recovered six tickets that rules missed and missed four that rules recovered on the first repetition. Single extraction had the highest recovery count in that condition. The tickets and customer responses are scripted. Repetitions of the same ticket do not increase the number of independent cases. [Matched takeover scenarios](dialogcheck/takeover_cases.json)

The grader recorded 0 false closures, 0 billing changes and 0 provider errors across all 640 sessions. The negative-control test separately exercises an incorrect customer confirmation. [Grader tests](tests/test_runtime.py)

The single-host reliability benchmark terminated the worker at three points, including after a receiver commit and before acknowledgement. All 90 recoveries produced exactly one expected side effect. Replacement-worker p95 through case completion was 70.27 ms. The 1-, 4- and 16-worker loads completed 100 cases each with zero incorrect outcomes. [Crash and load report](evidence/reliability.json)
