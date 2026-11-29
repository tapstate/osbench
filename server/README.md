# OSBench Run API

Starts both agents on the same prepared question at the same moment, streams every step to the page
as server-sent events, and scores both answers for the verdict card. Phase 1, step 1 of
[the plan](../docs/PLAN.md).

## Run it

```sh
cd server
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q tests                                # no databases or models needed
OSB_BACKEND=bedrock uvicorn --factory osbench.api:app_factory --port 8000
```

| Setting | Values |
| --- | --- |
| `OSB_BACKEND` | `bedrock` (default; AWS credentials from the usual chain, an IAM role on the VM), `claude-code` (local development only) |
| `OSB_DEV_MODEL` | model for the `claude-code` backend, default `opus` |
| `OSB_SANDBOX` | `docker` (default: no network, 1 CPU, 512 MB, 30 s per call) or `local` (tests only) |
| `OSB_SANDBOX_IMAGE` | Python image for the sandbox, default `python-data:3.12` (built by agent-state-bench's `stack/python-data.Dockerfile`) |
| `OSB_PG_DSN`, `OSB_MONGO_URI`, `OSB_BANK_DIR` | where the bank's source systems and the Tapstate view live (see `data/bank/arms.yaml`); use read-only users |
| `AWS_REGION` | Bedrock region, default `us-east-1` |

The bank data itself is not in this repository. Build it with
[agent-state-bench](https://github.com/tapstate/agent-state-bench)'s banking project, which splits it
into six systems and builds the Tapstate view.

## API

| | |
| --- | --- |
| `GET /api/questions` | the prepared questions, without expected answers |
| `GET /api/models` | the model picker for the active backend |
| `POST /api/runs` `{"question_id", "model"}` | starts a comparison, returns `{"id"}` |
| `GET /api/runs/{id}/events` | SSE: `queued`, `started`, then per agent `turn`, `tool` (system, query, rows, characters added to context) and `done`, then `verdict` |
| `GET /api/runs/{id}` | state and result |

## Model backends

- **Bedrock** gives the real token counts. The picker's models are in `data/models.yaml`; run
  `python scripts/check_models.py` with the account's credentials to confirm each id and its tool
  use before it goes live.
- **Claude Code headless**, signed in with a Claude subscription, is for local development only.
  Its token counts include Claude Code's own instructions and tool definitions, so runs are marked
  `comparable: false` and must never become recordings.
- **Fake** replays a fixed script of tool calls against the real tools, for tests.

## Not in this step

The change generator and checking answers against live data (expected answers are fixed for now),
budget and visitor limits, the replay library, and the page itself.

## Differences from the recorded runs

The tools behave as in the benchmark harness (stored results, a 10,000-character preview), but the
system prompt is this project's own, since the harness's prompt belongs to DAB, which has no license.
Token counts from this server are therefore not directly comparable with the recorded medians.
