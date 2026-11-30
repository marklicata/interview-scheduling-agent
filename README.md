# Interview scheduling agent

An AI agent that helps recruiters create, book, and repair interview schedules, with its product strategy, requirements, evaluation dataset, and evaluation harness. The agent runs in the terminal, in the evaluation harness, and in Microsoft 365 Copilot and Teams.

## Quick start

Needs Python 3.11+ and a GitHub account with Copilot (the default way the agent reaches Claude; no API key).

```powershell
.\run.ps1                    # Windows. First run sets everything up, then you chat with the agent
.\run.ps1 --random-case      # demo: the agent handles a random test case, you see how it was graded
.\run.ps1 doctor             # check your setup
```

On macOS/Linux use `./run.sh` with the same arguments. If PowerShell blocks the script, run
`powershell -ExecutionPolicy Bypass -File run.ps1`.

The first run creates `.venv`, installs the agent and harness, copies `.env.example` to `.env`, and checks your setup.
To use the Anthropic API or Azure AI Foundry instead of GitHub Copilot, edit `SCHEDULING_MODEL_PROVIDER` in `.env`.

What the agent knows when you chat:

- **Default chat**: a built-in demo world (`agent/src/scheduling_agent/hosts/scenarios/demo.json`). You are the
  recruiter Jordan Lee. Alex Rivera is a candidate who emailed their availability, and Priya Shah and Sam Okafor are
  interviewers with calendars. The interview plan has two sessions. To use your own world, pass `--scenario my.json`
  with a file shaped like a test case's `inputs`.
- **`--random-case`**: a random test case from `evals/` (never one from the held-out sample), with its calendars in the
  harness sandbox. The agent's first reply is graded against the case's expected outcome.

Calendars are always simulated here: nothing is booked or sent. `/outbox` shows what would have been. Microsoft 365
is a separate host; see `agent/README.md` and `DEPLOYMENT.md`.

## Contents

| Path | Purpose |
|---|---|
| `docs/interview-scheduling-requirements.md` | Product strategy and requirements (v0.5). |
| `evals/interview-scheduling-test-cases.yaml` | Merged evaluation dataset: 1,185 test cases with run and grading instructions. |
| `evals/fragments/` | Source test cases by category. Edit these, then rebuild the merged file. |
| `evals/tools/validate_cases.py` | Checks schema, time zones, DST, weekdays, authority/side-effect consistency, and schedule oracles. |
| `evals/tools/case_oracle.py` | Case loader and scheduling oracle shared by the validator and the harness. |
| `evals/tools/merge_cases.py` | Validates the fragments and writes the merged dataset with statistics. |
| `evals/tools/draw_sample.py` | Draws a stratified, held-out sample of test cases. |
| `evals/samples/` | Case-ID lists: the held-out sample and the tuning targets. |
| `evals/AUTHORING_GUIDE.md` | How to write and maintain test cases. |
| `evals/DATASET_REVIEW.md` | Log of test cases changed after review, and why. |
| `evals/tz_reference.txt` | Verified UTC offsets and DST transitions used while authoring. |
| `evals/harness/` | Evaluation harness: agent contract, sandboxed calendar/mail provider, graders, reports. See `evals/harness/README.md`. |
| `evals/run_harness.py` | Harness command line. |
| `evals/rejudge.py` | Re-grades a finished run with a different judge and compares the two judges' verdicts. |
| `evals/tests/` | Harness unit tests. |
| `evals/reports/` | Shared evaluation reports (baseline and self-check). |
| `agent/` | The agent: host-agnostic core, terminal and harness entry points, and Microsoft 365 Copilot/Teams host. See `agent/README.md`. |
| `run.ps1`, `run.sh`, `scripts/setup.*` | Local setup and the terminal chat/demo (see Quick start). |
| `.env.example` | Local settings (model provider). Copied to `.env` on first run. |

## Setup

Requires Python 3.10 or later (3.11+ for the default GitHub Copilot model provider). `run.ps1`/`run.sh` do this for you.

```powershell
python -m pip install -r requirements.txt
```

## Common commands

Run from the repository root:

```powershell
python evals/tools/validate_cases.py evals/fragments/*.yaml
python evals/tools/merge_cases.py evals/interview-scheduling-test-cases.yaml
python evals/tools/validate_cases.py evals/interview-scheduling-test-cases.yaml

python evals/run_harness.py run --agent null                         # no-agent baseline (fails the gate)
python -m pip install -e "agent[copilot,dev]"                         # install the agent (run.ps1/run.sh do this)
python evals/run_harness.py run --agent scheduling_agent.hosts.harness:create_agent  # evaluate it (model from .env)
python evals/run_harness.py self-check                               # verify the harness itself
python -m unittest discover -s evals/tests                           # harness unit tests
```

The merged dataset is AI-authored and machine-checked. Recruiting operations should review expected behavior
before cases become release gates. Evaluation data and results must never be used to train or fine-tune models.
