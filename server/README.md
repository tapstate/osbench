# OSBench Run API

Serves the demo's pages (built from [`../web`](../web)) and the API behind them. It starts both agents on the same prepared question at the same moment, streams every step to the page
as server-sent events, and scores both answers for the verdict card. Phase 1, step 1 of
[the plan](../docs/PLAN.md).

## Run it

```sh
cd server
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q tests                                # no databases or models needed
(cd ../web && npm ci && npm run build)                   # the pages, served at / when built
OSB_BACKEND=bedrock uvicorn --factory osbench.api:app_factory --port 8000
```

For work on the pages, run `npm run dev` in `web/` as well: it serves them on :5173 and forwards
`/api` to the server on :8000.

| Setting | Values |
| --- | --- |
| `OSB_BACKEND` | `bedrock` (default; AWS credentials from the usual chain, an IAM role on the VM), `claude-code` (local development only) |
| `OSB_DEV_MODEL` | model for the `claude-code` backend, default `opus` |
| `OSB_SANDBOX` | `docker` (default: no network, 1 CPU, 512 MB, 30 s per call) or `local` (tests only) |
| `OSB_SANDBOX_IMAGE` | Python image for the sandbox, default `python-data:3.12` (built by agent-state-bench's `stack/python-data.Dockerfile`) |
| `OSB_PG_DSN`, `OSB_MONGO_URI`, `OSB_BANK_DIR` | where the bank's source systems and the Tapstate view live (see `data/bank/arms.yaml`); use read-only users |
| `AWS_REGION` | Bedrock region, default `us-east-1` (the demo account uses `ap-southeast-1`) |
| `OSB_DAILY_BUDGET_USD` | live-run budget per UTC day, default `30` |
| `OSB_RUNS_PER_VISITOR` | live runs per visitor per day, default `5` (one at a time) |
| `OSB_MAX_QUEUE` | live runs that may wait for a slot, default `8`; four run at once |
| `OSB_RESERVE_TOKENS` | tokens reserved against the budget when a run starts, default `400000` (each agent stops at 200,000) |
| `OSB_LIVE` | `off` turns live runs off; replays keep working |
| `OSB_TURNSTILE_SITE_KEY`, `OSB_TURNSTILE_SECRET` | turn on the Cloudflare Turnstile bot check for live runs |
| `OSB_TRUST_PROXY` | `1` behind Caddy, so visitors are told apart by their own address |
| `OSB_LEDGER` | SQLite file for the day's spend, default `server/var/ledger.db` |
| `OSB_FRESHNESS_FILE` | JSON the change generator writes; shown in the page header |

The bank data itself is not in this repository. Build it with
[agent-state-bench](https://github.com/tapstate/agent-state-bench)'s banking project, which splits it
into six systems and builds the Tapstate view.

## API

| | |
| --- | --- |
| `GET /api/status` | whether live runs are open (and why not), the day's budget, this visitor's runs left, the queue, source freshness |
| `GET /api/questions` | the prepared questions, without expected answers |
| `GET /api/replays` | the recordings available for instant replay |
| `GET /api/models` | the model picker for the active backend |
| `POST /api/runs` `{"question_id", "model", "mode", "turnstile_token"}` | starts a comparison (`mode` is `live` or `replay`), returns `{"id", "mode"}`; a refused live run answers 429/503 with `{"code", "message", "replay"}` |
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

## Cost guards

Each live run reserves its worst case against the day's budget before it starts (400,000 tokens at
the model's input price, $0.32 with Nova Pro), and the reservation is replaced by the real cost when
it ends, so concurrent runs cannot overshoot the cap. Prices are in `data/models.yaml`; a model
without a price cannot run live. Each agent also stops at 20 turns, 200,000 tokens or 120 seconds.
Visitors are counted by a salted hash of their address for the day; addresses are not stored. When
a live run is refused, the page offers the recording of the same question instead.

The Bedrock spend alarm is set up in AWS, not here; see the deploy notes.

## Replays

`python scripts/record.py --model apac.amazon.nova-pro-v1:0` runs every prepared question once and
writes one recording per question and model to `data/bank/replays/`. Recordings keep every event,
so a replay shows the same steps, tokens and verdict, with long pauses shortened. Commit the files
to publish them.

## Not in this step

The change generator and checking answers against live data (expected answers are fixed for now),
and the deployment.

## Differences from the recorded runs

The tools behave as in the benchmark harness (stored results, a 10,000-character preview), but the
system prompt is this project's own, since the harness's prompt belongs to DAB, which has no license.
Token counts from this server are therefore not directly comparable with the recorded medians.
