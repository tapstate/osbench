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
| `OSB_ADMIN_TOKEN` | with Bedrock: a secret that unlocks the private "Claude Code headless" model for a browser that opened the site with `?admin=<secret>`; unset, there is none |
| `OSB_CC_MODEL` | the model the private Claude Code option runs, default `opus` |
| `OSB_SANDBOX` | `docker` (default: no network, 1 CPU, 512 MB, 30 s per call) or `local` (tests only) |
| `OSB_SANDBOX_IMAGE` | Python image for the sandbox, default `python-data:3.12` (built by agent-state-bench's `stack/python-data.Dockerfile`) |
| `OSB_BANKSRC_URL`, `OSB_BANKSRC_PASSWORD` | banksrc, the six source systems as Postgres schemas; the direct agent connects to each as its own read-only role (`deploy/banksrc-roles.sql`) |
| `OSB_MONGO_URI` | MongoDB with the Tapstate view (`views.bank_customer`) and the nightly warehouse (`bank_warehouse`), read-only user |
| `OSB_ORACLE_DSN` | the live checker's role on banksrc; when set, questions with a live answer are checked against the sources at run time |
| `OSB_WAREHOUSE_ANSWERS` | the answers as of the nightly load, written by the generator, so the verdict can mark stale answers |
| `OSB_SITE_TZ` | the site's clock for "today" and the 00:00 reset, default `Asia/Kolkata` |
| `AWS_REGION` | Bedrock region, default `us-east-1` (the demo account uses `ap-southeast-1`) |
| `OSB_DAILY_BUDGET_USD` | live-run budget per UTC day, default `30` |
| `OSB_RUNS_PER_VISITOR` | live runs per visitor per day, default `5` (one at a time) |
| `OSB_MAX_QUEUE` | live runs that may wait for a slot, default `8`; four run at once |
| `OSB_RESERVE_TOKENS` | tokens reserved against the budget when a run starts, default `400000` (each agent stops at 200,000) |
| `OSB_LIVE` | `off` turns live runs off; replays keep working |
| `OSB_TURNSTILE_SITE_KEY`, `OSB_TURNSTILE_SECRET` | turn on the Cloudflare Turnstile bot check for live runs |
| `OSB_MAIL`, `OSB_MAIL_FROM`, `OSB_NOTIFY_EMAIL`, `OSB_EMAIL_GATE_AFTER`, `OSB_EMAIL_LOG`, `OSB_RUNS_PER_VERIFIED`, `OSB_GATE_DB` | the e-mail gate after 3 questions, see [`deploy/EMAIL.md`](../deploy/EMAIL.md); with `OSB_MAIL` unset, addresses are logged to a file and nothing is mailed |
| `OSB_TRUST_PROXY` | `1` behind Caddy, so visitors are told apart by their own address |
| `OSB_LEDGER` | SQLite file for the day's spend, default `server/var/ledger.db` |
| `OSB_FRESHNESS_FILE` | JSON the change generator writes; shown in the page header |

The bank data itself is not in this repository. Build it with
[agent-state-bench](https://github.com/tapstate/agent-state-bench)'s banking project, which splits it
into six systems, loads them into banksrc (`dab/load_bank_to_postgres.py`) and builds the Tapstate view.

## API

| | |
| --- | --- |
| `GET /api/status` | whether live runs are open (and why not), the day's budget, this visitor's runs left, the queue, source freshness |
| `GET /api/questions` | the prepared questions, without expected answers |
| `GET /api/replays` | the recordings available for instant replay |
| `GET /api/models` | the model picker for the active backend |
| `GET /api/arms` | the agents a run can compare (direct, tapstate, warehouse) and the default pair |
| `POST /api/runs` `{"question_id", "model", "mode", "arms", "turnstile_token"}` | starts a comparison (`mode` is `live` or `replay`), returns `{"id", "mode"}`; a refused live run answers 429/503 with `{"code", "message", "replay"}` |
| `POST /api/verify/start` `{"email", "lang"}` | the e-mail gate: with no mailer, records the address and sets the pass cookie at once (`"verified": true`); with SES, mails a 6-digit code (and the tester notice); errors `invalid_email`, `too_soon`, `too_many`, `mail_failed` |
| `POST /api/verify/check` `{"email", "code"}` | checks the code and sets the pass cookie; errors `wrong_code` (with `attempts_left`), `expired`. Once the gate applies, `POST /api/runs` answers 403 `email_required` until then |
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

## The agents and the live data

A run compares two of three agents (`arms` in the request, default direct and Tapstate):

| Agent | Reads |
| --- | --- |
| `direct` | banksrc's six schemas, one read-only role per system, each seeing only its own schema |
| `tapstate` | Tapstate's view, one document per customer, kept current from banksrc by change capture |
| `warehouse` | the same view copied once a night at 00:00 into `bank_warehouse.customer`, with `_meta.loaded_at` |

The change generator (`scripts/generate.py`, `osbench/generator.py`) writes business events into
banksrc all day and runs the nightly job at 00:00 site time: reset banksrc to its baseline, wait
until Tapstate's view matches the sources, copy the view into the warehouse, and record each live
question's answer as of the load. Set it up once:

```sh
psql -d banksrc -v ro_password="'...'" -v oracle_password="'...'" -f ../deploy/banksrc-roles.sql
OSB_ORACLE_DSN=... python scripts/check_live.py     # live queries give the published answers
OSB_GENERATOR_DSN=... python scripts/generate.py --save-baseline
OSB_GENERATOR_DSN=... python scripts/generate.py --dry-run 50   # rolled back
OSB_GENERATOR_DSN=... OSB_VIEW_URI=... python scripts/generate.py   # the service
```

Questions with a `live` block (`data/bank/live.json`) have their expected answer computed from
banksrc when the run starts and every two seconds until both agents finish; any value seen counts
(`osbench/live.py`). The freshness questions there are about today's changes, so the warehouse
cannot answer them. Customers that single-customer questions are about are never changed by the
generator, so those questions keep their fixed answers.

`tests/test_live.py` covers the generator, the reset, the roles and live answers on a synthetic
banksrc; set `OSB_TEST_PG_DSN` to a Postgres the tests may create databases on.

## Retail

`OSB_DOMAIN=retail` runs the second industry (`docs/retail/DESIGN.md`): Larkmoor, a synthetic home and
apparel retailer in Singapore, in `retailsrc` with six schemas (oms, pos, inventory, loyalty, returns,
service), each with its own key formats. Everything is generated by `osbench/domains/retail.py`, so
there is no dataset to download: the baseline is the state at 00:00 of the business date, and the
generator service writes the new date's baseline every night instead of restoring a saved copy.

```sh
createdb retailsrc
OSB_GENERATOR_DSN=postgresql://.../retailsrc python scripts/reset_domain.py --domain retail
psql -d retailsrc -v ro_password="'...'" -v oracle_password="'...'" -f ../deploy/retailsrc-roles.sql
# Tapstate: apply data/retail/tapstate (six sources, five pipelines), then check the view
OSB_ORACLE_DSN=.../retailsrc OSB_VIEW_URI=... python scripts/check_view.py --domain retail
OSB_DOMAIN=retail OSB_GENERATOR_DSN=... OSB_VIEW_URI=... python scripts/generate.py   # the service
```

Without Tapstate, `reset_domain.py --view` writes the documents the view must hold into
`views.retail_*`, for development only: they do not follow later changes. `python
scripts/build_retail_questions.py` rewrites `data/retail/questions.json` and `live.json` from the model;
`tests/test_retail.py` checks them against SQL on Postgres.

## Not in this step

The deployment.

## Differences from the recorded runs

The tools behave as in the benchmark harness (stored results, a 10,000-character preview), but the
system prompt is this project's own, since the harness's prompt belongs to DAB, which has no license.
Token counts from this server are therefore not directly comparable with the recorded medians.
