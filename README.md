# OSBench

A public, side-by-side demo of how the shape of operational data changes an AI agent's work. A
visitor picks a prepared business question about a bank. The same question goes to two or three
agents at the same moment. They use the same model, prompt and tools, and only the data each one
reads differs. The page streams every query each agent sends and how much data comes back. It then
compares correctness, tokens, time and turns, and names a winner by fixed rules.

![The demo replaying a recorded run: the direct agent needs 9 tool calls and 32,238 tokens, the Tapstate agent 2 calls and 3,770 tokens, for the same correct answer](docs/images/demo-replay.png)

_"Total loan outstanding per customer segment", run with Kimi K3 on AWS Bedrock on 29 Nov 2026,
on the earlier Indian edition of the bank (amounts in rupees). Both agents are correct, and the
Tapstate agent uses 8.55x fewer tokens._

The site will run at osbench.tapstate.com, with the models called through AWS Bedrock. The question
set and its measured results build on [agent-state-bench](https://github.com/tapstate/agent-state-bench),
which in turn uses the agent harness of [DAB, the Data Agent Benchmark](https://github.com/ucbepic/DataAgentBench)
from UC Berkeley's EPIC Data Lab and Hasura PromptQL. The plan and design decisions are in
[docs/PLAN.md](docs/PLAN.md).

## Contents

- [How it fits together](#how-it-fits-together)
- [The three agents](#the-three-agents)
- [A run, step by step](#a-run-step-by-step)
- [The verdict](#the-verdict)
- [Live data: the change generator and the midnight reset](#live-data-the-change-generator-and-the-midnight-reset)
- [Live answer checking](#live-answer-checking)
- [Cost guards](#cost-guards)
- [Model backends](#model-backends)
- [The data page](#the-data-page)
- [Repository layout](#repository-layout)
- [Build and run](#build-and-run)
- [Coming next](#coming-next)

## How it fits together

The bank is synthetic: 944 customers in six source systems (core banking, cards, lending,
payments, CRM and insurance). Each system writes the customer key in its own format. All six live in
**banksrc**, a single Postgres database with one schema per system. That one copy is what every agent
ultimately reads, what Tapstate captures changes from, and what the change generator writes to.

```mermaid
flowchart TB
    gen["Change generator<br/>business events all day, reset at 00:00"]

    subgraph PG["Postgres: banksrc"]
        direction LR
        cbs[(cbs)] ~~~ cards[(cards)] ~~~ lending[(lending)] ~~~ payments[(payments)] ~~~ crm[(crm)] ~~~ insurance[(insurance)]
    end

    gen -- writes --> PG
    PG -- "change data capture" --> TS["Tapstate pipeline"]
    TS --> view[("views.bank_customer<br/>one document per customer")]
    view -- "copied nightly at 00:00" --> wh[("bank_warehouse.customer<br/>+ _meta.loaded_at")]

    subgraph SRV["OSBench server (FastAPI)"]
        direction LR
        A1["Direct sources agent"]
        A2["Nightly warehouse agent"]
        A3["Tapstate agent"]
        oracle["Live answer checker"]
        verdict{{"Verdict"}}
    end

    PG -- "6 read-only roles,<br/>one schema each" --> A1
    wh -- "read-only" --> A2
    view -- "read-only" --> A3
    PG -- "osb_oracle role" --> oracle
    A1 & A2 & A3 & oracle --> verdict

    bedrock["AWS Bedrock<br/>(the model, via the Converse API)"] <--> SRV
    verdict -- "every step and the verdict,<br/>as server-sent events" --> web["Web page (React)"]
```

## The three agents

| Agent | Reads | Shown |
| --- | --- | --- |
| **Direct sources** | banksrc's six schemas. Each system is reached through its own login (`osb_cbs`, `osb_cards`, ...), which can read only that system's schema, so a query cannot join across systems. The agent has to find and reconcile six key formats itself. | Every question |
| **Tapstate** | One MongoDB collection, one document per customer, kept current from the same six systems by change data capture. | Every question |
| **Nightly warehouse** | The same documents, copied once a night at 00:00 site time, with the load time in `_meta`. It holds nothing from today. | Freshness questions, beside the other two |

Freshness questions (marked with a "Current time" line) are ones that today's changes decide. An
example is "how many customers with a frozen card had a debit posted today?" For these, the page
shows all three agents side by side. On a narrow screen they appear as tabs. Other questions compare
direct sources with Tapstate. The settings popup lets a visitor pick any pair, or all three.

![A freshness question with all three agents: the warehouse agent's answer is marked stale](docs/images/three-agents.png)

_The three-agent layout, shown here with the development backend and a scripted agent. The
warehouse agent's answer was right as of the nightly load, so the verdict marks it stale._

Each agent gets the same system prompt and the same four tools: query a database, list its
tables, run Python on stored results, and return the answer. The only difference is the database
description: [`descriptions/direct.txt`](server/data/bank/descriptions/direct.txt),
[`tapstate.txt`](server/data/bank/descriptions/tapstate.txt) or
[`warehouse.txt`](server/data/bank/descriptions/warehouse.txt). Agent configuration is in
[`server/data/bank/arms.yaml`](server/data/bank/arms.yaml).

## A run, step by step

```mermaid
sequenceDiagram
    autonumber
    participant P as Page
    participant API as Run API
    participant G as Guards
    participant O as Live checker
    participant D as Direct agent
    participant T as Tapstate agent
    participant B as Bedrock

    P->>API: POST /api/runs {question, model, mode, arms}
    API->>G: admit? (budget, visitor allowance, queue)
    G-->>API: yes, cost reserved
    API-->>P: {id}
    P->>API: GET /api/runs/{id}/events (SSE)
    API->>O: expected answer from banksrc, now
    par same moment
        API->>D: start
        API->>T: start
    end
    loop each turn, until return_answer or a limit
        D->>B: messages + tools
        B-->>D: tool call
        D->>D: run query or Python, store result
        D-->>P: turn, tool events (query, rows, chars added)
    end
    O->>O: recompute every 2 s while agents run
    T-->>P: (same, in parallel)
    API->>API: score each answer, compare tokens
    API-->>P: verdict
    API->>G: replace reservation with real cost
```

- **Events.** The stream sends `queued` and `started`. Then, for each agent, it sends `turn`,
  `tool` (system, query, rows returned, characters added to the context) and `done`. Last comes
  `verdict`. Events are kept in memory, so a page that connects late still sees the whole run
  ([`runs.py`](server/osbench/runs.py)).
- **Tool results.** These are handled the way the benchmark harness handles them, so token counts
  stay comparable. Every result is stored as `var_call_<n>`. A result over 10,000 characters is
  shown to the model only as a preview, and Python code can read every stored result by name
  ([`tools.py`](server/osbench/tools.py)).
- **Python sandbox.** Python runs in a fresh Docker container per call. It has no network, 1 CPU,
  512 MB, a read-only root and a 30-second limit ([`sandbox.py`](server/osbench/sandbox.py)).
- **Limits.** Each agent stops at 20 turns, 200,000 tokens or 120 seconds.
- **Read-only access.** Every database connection is read-only. The server refuses to run agent
  SQL as a Postgres superuser, and MongoDB stages that write or run code (`$out`, `$merge`,
  `$where`, `$function`) are refused.
- **Replays.** A recorded run keeps every event, and "Instant replay" plays it back exactly, with
  long pauses shortened. When a question has a recording, it also covers visitors while live runs
  are off, over budget or queued out ([`replays.py`](server/osbench/replays.py)). Recordings are
  made with `scripts/record.py` and live in `server/data/bank/replays/`. None are published for the
  current edition of the data yet.

## The verdict

[`verdict.py`](server/osbench/verdict.py) applies the rules printed on the page:

1. A correct answer beats a wrong one. Answers are checked by the benchmark's own answer checker
   ([`checker.py`](server/osbench/checker.py)): counts, money within a tolerance, ids, and labelled
   values.
2. If both agents are correct, the one with fewer tokens wins when the other used **1.2x or more**.
   Otherwise the result is a tie.
3. With three agents, the winner is the correct agent with the fewest tokens, if the next correct
   agent used at least 1.2x as many. Otherwise the result is a tie among the agents within 1.2x of
   the fewest.
4. If no agent is correct, there is no winner.

On a live question, a wrong answer that matches the sources as of the last nightly load is marked
**stale** rather than just wrong. The card also gives each agent's figures over Tapstate's, and
compares them with the recorded median for the question and model when one exists.

## Live data: the change generator and the midnight reset

[`generator.py`](server/osbench/generator.py), run as a service by
[`scripts/generate.py`](server/scripts/generate.py), writes business events into banksrc all day.
Tapstate picks them up within about a second. Each event is one Postgres transaction that follows
the source systems' own rules:

| System | Events | Default rate per hour |
| --- | --- | --- |
| Core banking | debits and credits with their balance updates (never below the available balance) | 360 |
| Cards | freezes and unfreezes | 60 |
| Payments | mandates paused, resumed and executed | 60 |
| Lending | loan instalments: a debit, outstanding and tenure down, next due date on | 6 |
| Insurance | premium payments | 6 |
| CRM | service requests opened and closed; segment changes | 6 and 2 |

Debits the balance cannot cover are skipped, so the number of changes actually written is lower
than the sum of the rates. Values such as channels, amounts, statuses and descriptions are drawn
from the data itself, so new rows look like the published ones. The generator is seeded, so the
same seed and day give the same events, and a few accounts are busy while most are quiet. Customers
named in single-customer questions are never touched, so those questions keep their fixed answers.

```mermaid
flowchart LR
    start(["Service starts"]) -- "no warehouse load from today?<br/>run the nightly job first" --> W
    W["Writing events<br/>all day"] -- "midnight, site time" --> P["Pause writes"]
    P --> R["Restore banksrc<br/>to osb_baseline"]
    R --> C["Wait until Tapstate's view<br/>matches the sources"]
    C --> L["Copy the view into bank_warehouse;<br/>record the answers as of the load"]
    L -- "new day" --> W
```

The baseline is a copy of the published data in the `osb_baseline` schema. It is saved once with
`--save-baseline` and readable only by the owner. The reset applies only the differences, children
before parents, so Tapstate replays a small change set. The warehouse copy is built in a side
collection and swapped in whole, so the warehouse agent never sees a half-loaded copy. The
generator writes a small freshness file every few seconds: events today, last write, Tapstate's lag
and the last warehouse load. The page header shows it.

## Live answer checking

When the data moves, a fixed expected answer would be wrong by the afternoon. Questions with a
`live` block in [`live.json`](server/data/bank/live.json) carry SQL that computes the expected
answer from banksrc. The checker ([`live.py`](server/osbench/live.py)) runs it as the `osb_oracle`
role, which can read every schema and is never given to an agent:

- **When:** when the run starts, then every 2 seconds until the last agent finishes. Each pass
  reads one consistent snapshot (repeatable read).
- **What counts:** any value the answer took during the run is accepted, because a change can land
  between an agent's query and its reply. The verdict says when that happened.
- **Stale answers:** the generator writes the answers as of each nightly load to
  `OSB_WAREHOUSE_ANSWERS`. That file is how the verdict tells a stale answer from a wrong one.
- **Text:** a question's `{now}` and `{today}` are filled with the site clock when the run starts.

[`scripts/check_live.py`](server/scripts/check_live.py) runs every live query against the data
and compares the results with the published answers. Run it after any change to the data or the
queries.

## Cost guards

[`guards.py`](server/osbench/guards.py) keeps a public demo from running up a bill:

- **Daily budget:** default $30 per UTC day. Each live run reserves its worst case before it starts
  (400,000 tokens at the model's input price, 1.5x that for three agents). The real cost replaces
  the reservation when the run ends, so concurrent runs cannot overshoot the cap. The spend is kept
  in SQLite, so a restart doesn't reset it.
- **Per visitor:** 5 live runs a day, one at a time. Visitors are told apart by a salted daily hash
  of their address, and addresses are not stored.
- **Queue:** four runs at once and a bounded queue. A refused live run is offered the recording of
  the same question when there is one.
- **Optional extras:** a Cloudflare Turnstile bot check, and `OSB_LIVE=off` to turn live runs off
  while replays keep working.
- **Prices:** these are in [`data/models.yaml`](server/data/models.yaml), and a model without a
  price cannot run live. An AWS Budgets alarm on Bedrock spend is the backstop
  ([`deploy/aws-budget.sh`](deploy/aws-budget.sh)).

## Model backends

| Backend | Use | Token counts |
| --- | --- | --- |
| **Bedrock** (`OSB_BACKEND=bedrock`, default) | The public site and recordings. It uses the Converse API with credentials from the usual AWS chain (an IAM role on the VM), and no key is stored. | Real. These are the numbers the site publishes. |
| **Claude Code headless** (`OSB_BACKEND=claude-code`, or the private model below) | Local development and the owner's self-testing, signed in with their own Claude subscription. The four tools are served to it by [`mcp_server.py`](server/osbench/mcp_server.py). | Measured like Bedrock: one turn per model call, tokens from each call's reported usage, the same limits. Not comparable, though: our system prompt replaces Claude Code's, but it still adds about 1,500 tokens of its own context to every call. Runs are labelled and never recorded. |
| **Fake** | Tests. It replays a fixed script of tool calls against the real tools. | Scripted |

**Private model for self-testing.** With the Bedrock backend, setting `OSB_ADMIN_TOKEN` to a secret adds
"Claude Code headless" (`claude-code:opus`; `OSB_CC_MODEL` picks another) to the model picker, but only
for a browser that has opened the site once with `?admin=<secret>` (kept in that browser; `?admin=`
forgets it). Its runs use the server's own `claude` sign-in, skip the visitor limits and the budget, and
are never offered to visitors.

`python server/scripts/check_models.py` lists the account's Bedrock models and probes each one with
a single tool call. Run it before turning a model on in the picker.

## The data page

`/data` shows what the agents actually read. It lists each source system's tables, columns, row
counts and a few sample rows, the key-format table that shows how each system writes the same
customer, and one consolidated Tapstate document. It reads through the same read-only connections
as the agents ([`catalog.py`](server/osbench/catalog.py), `GET /api/data`). What to feature comes
from [`catalog.yaml`](server/data/bank/catalog.yaml). E-mail addresses and phone numbers are
hidden.

## Repository layout

```
server/
  osbench/            the Run API and engine
    api.py            HTTP routes and server-sent events
    runs.py           one comparison: agents started together, events, verdict
    tools.py          the four agent tools and read-only database connections
    sandbox.py        Python in a locked-down container
    backends/         bedrock, claude_code (dev), fake (tests)
    verdict.py        scoring and the winner rules
    checker.py        answer checking, from agent-state-bench
    live.py           live expected answers and the site clock
    generator.py      source change events, baseline, reset, warehouse load
    guards.py         budget, per-visitor limits, queue, bot check
    replays.py        recorded runs
    catalog.py        the data page
  scripts/            generate.py, check_live.py, record.py, check_models.py
  data/bank/          arms.yaml, questions.json, live.json, descriptions/, catalog.yaml, replays/
  data/models.yaml    the model picker, with prices
  tests/              pytest; test_live.py needs a scratch Postgres
web/                  React + Vite: home, demo, data and methods pages, guided tour
deploy/               systemd units, Caddyfile, setup.sh, SQL and Mongo role scripts, AWS budget alarm
docs/PLAN.md          the plan and the decisions behind it
```

## Build and run

You need Python 3.12, Node 18 or later, and Docker (for the Python sandbox). The bank data is not
in this repository: build it with [agent-state-bench](https://github.com/tapstate/agent-state-bench)'s
banking project. That project splits the data into six systems, loads banksrc
(`dab/load_bank_to_postgres.py`) and runs the Tapstate stack that builds `views.bank_customer`.

### 1. Tests (no databases or models needed)

```sh
cd server
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q tests
```

The generator, reset, role and live-answer tests in `tests/test_live.py` build a small synthetic
banksrc. To run them, point `OSB_TEST_PG_DSN` at a Postgres where they may create databases, for
example `postgresql://postgres@127.0.0.1:55432/postgres`. Without it they are skipped.

### 2. Local development

```sh
# the pages
(cd web && npm ci && npm run build)          # served by the server at / once built

# the server, against your local bank stack
export OSB_BACKEND=claude-code                # or bedrock, with AWS credentials
export OSB_BANKSRC_URL=postgresql://127.0.0.1:55432/banksrc OSB_BANKSRC_PASSWORD=...
export OSB_MONGO_URI="mongodb://127.0.0.1:27017/?directConnection=true"
cd server && uvicorn --factory osbench.api:app_factory --port 8000

# for work on the pages: live reload on :5173, /api forwarded to :8000
(cd web && npm run dev)
```

Without `OSB_ORACLE_DSN`, the freshness questions are refused and the rest run against fixed
answers. Replays, where recordings exist, need no databases or model at all: set `OSB_LIVE=off`
and pick "Instant replay". [`server/README.md`](server/README.md) lists every setting and API route.

### 3. Live data (roles, baseline, warehouse, generator)

Run these once, as the banksrc owner, on a machine where the bank stack is up:

```sh
# the six per-system roles and the checker's role; revokes PUBLIC's rights on banksrc
psql -d banksrc -v ro_password="'...'" -v oracle_password="'...'" -f deploy/banksrc-roles.sql

cd server
OSB_ORACLE_DSN=postgresql://osb_oracle:...@127.0.0.1:55432/banksrc \
  python scripts/check_live.py                 # every live query gives the published answer

export OSB_GENERATOR_DSN=postgresql://postgres:...@127.0.0.1:55432/banksrc   # owner; never an agent role
python scripts/generate.py --save-baseline     # copy the published data to osb_baseline
python scripts/generate.py --dry-run 50        # 50 events, rolled back
OSB_VIEW_URI=... OSB_ORACLE_DSN=... OSB_WAREHOUSE_ANSWERS=server/var/warehouse_answers.json \
  python scripts/generate.py --nightly-now     # first warehouse load
```

Then run `python scripts/generate.py` as a service. On a test box, use a systemd user unit; on the
public host, use [`deploy/osbench-generator.service`](deploy/osbench-generator.service). Give the
server the same `OSB_ORACLE_DSN`, `OSB_WAREHOUSE_ANSWERS`, `OSB_FRESHNESS_FILE` and `OSB_SITE_TZ`.

### 4. A test box (box-1 style)

On a test box, the site runs from a checkout under the user's home, next to the bank stack's
containers:

- **Site:** a small `serve.sh` loads an env file (`~/.config/osbench/live.env`) and starts
  `uvicorn --factory osbench.api:app_factory --host 127.0.0.1 --port 8765`. Keep the env file
  chmod 600.
- **Generator:** a `systemd --user` unit with `EnvironmentFile=` for the same env file plus one
  holding the generator's owner DSN. Run `loginctl enable-linger` so it keeps running after logout.
  Stop it with `systemctl --user stop osbench-generator`.
- **To update:** `git pull`, `npm ci && npm run build` in `web/`,
  `pip install -r server/requirements.txt`, then restart the site. The generator only needs a
  restart when its own code changes. Avoid 00:00 site time, when the nightly job runs.

### 5. The public site

[`deploy/README.md`](deploy/README.md) covers the public site. One EC2 instance in ap-southeast-1
runs the bank stack, the generator, the server as `osbench.service`, the sandbox containers and
Caddy for HTTPS. It also covers the IAM role, the budget alarm, DNS, and the security notes. Each
step that costs money or makes the site public needs an explicit go-ahead.

## Coming next

- A Singapore edition of the bank is in progress. It adds local names, addresses and phone numbers,
  amounts in Singapore dollars at local price levels (not converted at the exchange rate), PayNow,
  GIRO and FAST payment rails, and 00:00 Singapore time for the nightly reset.
  Key formats and the mechanism stay the same.
- Hospitality and retail datasets will follow, as described in the plan.

## License

Apache 2.0, see [LICENSE](LICENSE). `server/osbench/checker.py` is copied from agent-state-bench
(Apache 2.0). DAB's system prompt is not used, because DAB has no license; the agents' prompt is
this project's own.
