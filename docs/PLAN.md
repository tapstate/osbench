# Side-by-side agent demo: plan and design

Status: proposed, 2026-11-29.

## Summary

The app is a public, always-on demo. A visitor picks a prepared question, the same question goes to two agents at once, and the page shows each agent's queries as they happen and then a side-by-side verdict. It is not a benchmark runner: there are no batch runs, no submissions and no leaderboard.

- **Phase 1:** the bank dataset (six source systems), a list of prepared questions about one customer or many, and two agents: one reading the sources directly, one reading Tapstate's consolidated record.
- **Phase 2:** more agents to pick from (consolidated but not pre-joined, nightly warehouse, optimized direct sources) and two more industries: hospitality and retail.

The site will live at osbench.tapstate.com, and both agents call Claude through AWS Bedrock.

What visitors should expect, from 1,080 recorded bank runs: about the same tokens on single-system questions, 1.5–2.3x fewer for Tapstate on one customer across several systems, and 1.8–6.4x fewer on questions about many customers. The demo shows ties and losses as they happen.

## What a visitor sees

One page, two columns, about a minute from question to verdict.

1. **Pick a question** from the list, grouped as one customer or many customers, with the systems each one touches shown as tags.
2. **Run.** Both agents start at the same moment on the same question. A timer runs above each column.
3. **Watch both work.** Each column streams the agent's steps: every query it sends (SQL or MongoDB, shown as code), which system it went to, how many rows came back and how many characters landed in the agent's context. A running token counter and turn counter sit at the top of each column.
4. **See the verdict** when both finish: a summary card across both columns with correct or not, tokens, latency, turns, the ratio between the two, and who wins.
5. **Dig in or try another.** Each column can expand to the full trace and the final answer text, with the expected answer beside it.

## Phase 1 dataset and questions

Phase 1 uses the bank dataset, because it is already split into six systems, has 24 questions with checked answers, and has 1,080 recorded runs to set expectations. The six systems are core banking, cards, lending, payments, CRM and insurance, on Postgres, SQLite, DuckDB and MongoDB, each writing customer and account keys in its own format. Tapstate builds one document per customer (944) from them. The data is synthetic.

The launch list is 12 of the 24 questions, chosen so visitors see the whole range, including ties. Token figures are medians from the 25 Nov 2026 batch (Claude Opus 5.5, 5 runs each), direct sources against Tapstate.

| Group | Question | Systems | Direct | Tapstate | Ratio |
| --- | --- | --- | --- | --- | --- |
| One system (control) | How many credit cards are currently frozen? | 1 | 15.1k | 15.3k | 1.0x |
| One system (control) | Total outstanding across all home loans | 1 | 15.4k | 15.9k | 1.0x |
| One customer | One customer's frozen cards and the accounts they link to | 2 | 37.6k | 16.6k | 2.3x |
| One customer | One customer's active mandates on savings, and their monthly total | 2 | 24.9k | 16.1k | 1.5x |
| One customer | One customer's balances, cards not frozen and loan outstanding | 4 | 27.4k | 16.3k | 1.7x |
| One customer | One customer's count of accounts, cards, deposits, loans, policies and mandates | 5 | 39.4k | 22.9k | 1.7x |
| Many customers | Total savings balance of HNI-segment customers | 2 | 58.6k | 31.8k | 1.8x |
| Many customers | Savings accounts with both a frozen card and an active UPI autopay mandate | 3 | 89.5k | 47.5k | 1.9x |
| Many customers | HNI customers with a home loan and a paused mandate | 4 | 108.7k | 21.5k | 5.1x |
| Many customers | IT-sector customers with an ATM debit in late June and a frozen debit card | 3 | 118.9k | 25.7k | 4.6x |
| Many customers | Total loan outstanding per customer segment | 2 | 105.2k | 16.4k | 6.4x |
| Many customers | Customers holding a deposit, a loan, a policy and a credit card | 4 | 191.1k | 30.9k | 6.2x |

In Phase 1 both agents read the same fixed snapshot of the bank, so the expected answers are fixed and the two agents' answers can be compared directly. Before launch, the bank dataset's license must be confirmed to allow showing its records on a public site.

## The two agents

The two columns differ only in the data their tools reach; everything else is held the same, and the page says so under the columns.

| | Direct sources | Tapstate |
| --- | --- | --- |
| Reads | The six source databases, each with its own key format | One MongoDB collection, one document per customer, kept current by Tapstate from the six sources |
| Description given | Each source's tables, no join hints | The collection's fields and guarantees, no per-question hints |
| Same in both | Model, system prompt, tools (query a database, list tables, run Python, submit answer), turn and time limits | |

Visitors pick the model from a list of Bedrock models (see Model backend); both agents always use the same one.

## Source change generator (moved to Phase 2)

Decided on 29 Nov: the generator moves to Phase 2. With only two agents that both read current data, live changes would not change who is right or the token gap; they only show Tapstate's lag. They pay off once the nightly-warehouse agent is added, because that is when stale answers appear. The design below stays as the Phase 2 plan.

Decided on 29 Nov, with the warehouse agent: every agent reads `banksrc`, the Postgres copy of the six systems that Tapstate captures changes from, and the generator writes only there. The direct agent reaches each system through its own read-only role that sees only that system's schema (`deploy/banksrc-roles.sql`), so the systems stay separate and keep their own key formats, but they are all Postgres now rather than Postgres, SQLite, DuckDB and MongoDB. The direct agent's recordings are made again on this setup. As built: `server/osbench/generator.py`, `server/scripts/generate.py`, `server/osbench/live.py`.

A generator writes realistic business events into the six source systems, and Tapstate picks them up by change capture.

| System | Events written | Rate (proposed) |
| --- | --- | --- |
| Core banking | Debits and credits with updated balances, new fixed or recurring deposits | About 1 per second |
| Cards | Card freezes and unfreezes, credit limit use | About 1 per minute |
| Payments | Mandates created, paused, resumed and executed | About 1 per minute |
| Lending | EMI payments that lower outstanding amounts, new loans | A few per hour |
| CRM | Service requests opened and closed, segment changes | A few per hour |
| Insurance | Premium payments, new policies | A few per hour |

How it fits the demo:

- **Rules keep data valid.** Every event goes through the source's own rules (a debit never takes a balance below zero, a frozen card stays linked to its account), so the six systems stay consistent with each other.
- **Expected answers are computed at run time.** When a comparison starts, the checker computes the expected answer from the sources at that instant. If the data an answer depends on changes during the run, both the start and the end value are accepted and the verdict card says the data moved.
- **Freshness is shown on the page.** A small readout shows the generator's latest write and Tapstate's lag behind it (measured on bank at p50 0.54 s, p99 0.97 s).
- **Data stays bounded.** The sources reset to the published baseline every night at 00:00 site time, and the generator starts again from there. The same reset is the nightly warehouse's load time in Phase 2.
- **Reproducible.** The generator is seeded, so a recorded run can be replayed against the same sequence of events.

## Live view and the verdict

The live view streams each tool call as it completes, and the verdict uses fixed rules shown on the page, so a visitor can see why one side won.

Streamed per step:

- The query text and the system it went to.
- Return size: rows returned and characters added to the agent's context, with the first rows shown folded.
- Running totals: tokens (input, cache read and output), turns, and elapsed seconds.

The verdict card:

| Line | How it is computed |
| --- | --- |
| Correct | The submitted answer checked against the expected answer by the bank benchmark's existing checker; no answer submitted counts as wrong |
| Tokens | All input, cache and output tokens over the run |
| Latency | Seconds from start to submitted answer |
| Turns and queries | Model turns and tool calls |
| Ratio | Direct tokens divided by Tapstate tokens, and the same for latency |
| Winner | A correct answer beats a wrong one. If both are correct, fewer tokens wins when the ratio is 1.2x or more, otherwise it is a tie. If both are wrong, no winner. |

Under the card, one line puts the run in context, for example: "In 5 recorded runs of this question, the median ratio was 5.1x." One live run can vary, and this keeps a lucky or unlucky run from being read as the result.

## Architecture and hosting

One small service starts both agents, streams their steps to the page and scores them; the two agents differ only in the data path below them.

```mermaid
flowchart TB
  B["Visitor's browser<br/>question list, two live columns, verdict card"] <-->|steps| API["Run API<br/>budget, visitor limits, queue, bot check, checker"]
  API <-->|runs| R["Replay library<br/>every live run stored, plays when budget ends"]
  API -->|same question, same moment| D["Direct sources agent"]
  API -->|same question, same moment| T["Tapstate agent"]
  D -->|read-only queries| S["Source systems<br/>six databases, own key formats"]
  T -->|read-only queries| V["Tapstate view<br/>one document per customer, kept current"]
  G["Change generator<br/>business events all day"] -->|writes| S
  S -->|CDC| V
```

Everything runs on one EC2 VM, in the same AWS region as Bedrock, with Docker Compose: the Run API, the six source databases, MongoDB and Tapstate, and the Python sandbox. The Run API calls Claude on AWS Bedrock for both agents, with an IAM role on the VM, so no API key is stored in the app. The page is static and can sit on a CDN, so it stays up even while the VM is down for an update, and falls back to replays.

## Model backend

The connection to the model is switchable, set by one setting in the Run API, so the same app runs in development and on the public site.

| Backend | Used for | Token numbers |
| --- | --- | --- |
| AWS Bedrock, model picked by the visitor | The public site, and every number we publish | Real: the counts Bedrock reports for each call |
| Claude Code headless mode, signed in with a Claude subscription | Local development and personal testing only, never the public site | Not comparable: Claude Code adds its own instructions and tool definitions to every turn, so the page labels these runs "dev backend, tokens not comparable" and they never enter the replay library |

### Model picker

Visitors pick the model, and both agents use it. The public picker lists common Bedrock models and leaves out Claude and OpenAI models on cost. The catalog is `server/data/models.yaml`; every entry is confirmed with `server/scripts/check_models.py` (it lists the account's models and runs a one-tool probe) before it goes live, since model ids vary by region.

| Model | Tool use for these agents | In the public picker |
| --- | --- | --- |
| Amazon Nova Pro (default) | Good | Yes |
| Llama 4 Maverick | Good | Yes |
| Mistral Large | Good | Yes |
| DeepSeek V3.1 | Good | Yes |
| Qwen3 235B, Qwen3 Coder 480B | Good | Yes |
| Amazon Nova Lite, Llama 3.3 70B | Weak: often stalls or never submits an answer on many-customer questions | Yes, grouped as "may not finish" |
| Amazon Nova Micro, Cohere Command R+ | Weak | No |
| DeepSeek R1 | None: no tool use in Converse | No |
| Claude Opus 5.5 | Good | No: kept only for recording and checks |

Every recorded median so far was made with Claude Opus 5.5 and the benchmark harness's own prompt. The verdict card names the model of the run, and it compares with a recorded median only when one exists for that same model and question; otherwise it says there is none yet. Recordings per model build up from live runs.

Both backends get the same prompt, tools and data. Heavy testing on the subscription backend runs into the plan's usage limits, because many-customer questions use 100k tokens or more per run, so ratio checks are done on Bedrock.

## Cost and abuse controls

Each comparison runs two real agents and costs about $0.10–0.40 at Claude Opus list price on Bedrock, and much less with the models in the public picker, so a public page needs a budget and a fallback. Proposed: live runs on a shared daily budget, and a clearly labelled recorded replay when the budget is used up.

| Mode | When | Who pays |
| --- | --- | --- |
| Live | Default, while the day's budget lasts | Project budget, $30 a day (about 75–300 comparisons) |
| Recorded replay | Budget used up, or the visitor picks "instant"; plays a stored run at real speed, labelled as recorded | Nobody |

Controls on every live run:

- **Prepared questions only in Phase 1.** No free-text input, which removes most prompt-injection and abuse paths.
- **Bedrock spend alarm:** an AWS Budgets alert at the $30 daily cap, as a backstop to the app's own counter.
- **Bot check and per-visitor limit:** a Turnstile-style check, then 5 live comparisons per visitor per day.
- **Bounded runs:** 20 turns or 120 seconds per agent, and at most 4 comparisons at once; extra visitors wait in a queue with their position shown.
- **Read-only data:** agents connect with read-only users to databases holding only the demo data.
- **Sandboxed Python:** each call runs in an isolated container with no network, 30 s CPU and 512 MB.
- **Recorded runs grow the replay library:** every live run is stored, so popular questions always have fresh replays.

## Phase 2: more agents and industries

Phase 2 turns the two fixed columns into two pickers: the visitor chooses any two agents, then the industry and question. The page and verdict stay the same.

| Agent | What it reads | What it shows |
| --- | --- | --- |
| Direct sources | The raw systems (Phase 1) | The baseline |
| Optimized direct sources | The same systems with key-format and join hints, or one clean API per system | Whether better docs or APIs close the gap; an early spike with clean per-system APIs showed about 1.3x |
| Consolidated, not pre-joined | One store with entities resolved, one collection per source | How much comes from resolving keys versus pre-joining |
| Tapstate, pre-joined | One document per customer (Phase 1) | The consolidated case |
| Nightly warehouse | The pre-joined data as of 00:00 | Staleness: needs a replayed business day and a clock on the page |

The warehouse agent comes with the change generator: it is loaded once at 00:00, so by mid-day the page can show its answers drifting from the live sources while the Tapstate agent keeps up.

Industries in Phase 2 are **hospitality** and **retail**. Each needs a dataset with a license that allows public hosting, split into several source systems with their own engines and key formats, so the cross-system work is realistic:

- **Hospitality:** for example reservations, property management (rooms and stays), point of sale, loyalty and CRM. One-guest question: what does this guest owe across room, restaurant and spa charges right now. Many-guest question: which loyalty-tier guests arriving today have an unresolved complaint.
- **Retail:** for example e-commerce orders, store point of sale, inventory, loyalty and returns. One-customer question: this customer's open orders, returns in progress and loyalty balance. Many-customer question: which customers with orders awaiting stock would be affected by a store transfer delay.

Dataset candidates for both are still to be chosen. Manufacturing, from AdventureWorks (MIT), stays a candidate for a later phase.

## Build steps

Phase 1 is six steps, each one testable on its own.

1. **Run API.** Wrap the existing bank harness so one request starts both agents and streams their steps as server-sent events. Reuse the existing checker for the verdict. The model backend is a setting: Claude Code headless for local development, Bedrock for real numbers.
2. **Page.** The question list, the two streaming columns and the verdict card, in React.
3. **Replay library.** Load the recorded runs whose traces have per-step detail, and play them through the same page.
4. ~~Change generator and live checker~~: moved to Phase 2, with the nightly-warehouse agent. Phase 1 runs on a fixed snapshot.
5. **Controls.** Budget cap, Bedrock spend alarm, per-visitor limit, bot check and queue.
6. **Deploy** to one EC2 VM with the data stack, at osbench.tapstate.com.

## Open decisions

Decided: AWS Bedrock for the model, osbench.tapstate.com for the site, a $30 daily live budget, a source change generator with the warehouse agent in Phase 2 (Phase 1 runs on a fixed snapshot), and hospitality and retail for Phase 2.

Still open:

- VM size: about 8 vCPU and 32 GB on EC2 (about $150–250 a month).
- Datasets for hospitality and retail.
- License check of the bank dataset for public display.
