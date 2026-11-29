"""Records live runs into the replay library (data/<domain>/replays/).

  python scripts/record.py --model apac.amazon.nova-pro-v1:0             # every prepared question
  python scripts/record.py --model apac.amazon.nova-pro-v1:0 bank-q2 bank-q7

Runs one question at a time on the configured backend (OSB_BACKEND, default bedrock) and the same
databases as the server, then writes one JSON file per question and model, replacing an older
recording of the same pair. Recordings from a backend whose token counts are not comparable with
Bedrock (the Claude Code development backend) are refused unless --dev is given; those files are
marked comparable: false and the page labels them so.

Bedrock spend: roughly $0.02-0.30 per question with Nova Pro; the run prints each run's cost.
"""
import argparse
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from osbench.api import make_backend  # noqa: E402
from osbench.config import DATA_DIR, load_domain, load_models  # noqa: E402
from osbench.guards import Price  # noqa: E402
from osbench.replays import ReplayLibrary  # noqa: E402
from osbench.live import Oracle  # noqa: E402
from osbench.runs import RunManager  # noqa: E402


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("questions", nargs="*", help="question ids (default: all)")
    ap.add_argument("--model", required=True)
    ap.add_argument("--domain", default=os.environ.get("OSB_DOMAIN", "bank"))
    ap.add_argument("--arms", default=None, help="the two agents, e.g. warehouse,tapstate (default: the domain's pair)")
    ap.add_argument("--dev", action="store_true", help="allow a backend whose tokens are not comparable")
    ap.add_argument("--max-run-cost", type=float, default=0.50,
                    help="stop recording after a run that cost more than this many dollars (default 0.50)")
    a = ap.parse_args()
    backend = make_backend(os.environ.get("OSB_BACKEND", "bedrock"))
    if not backend.comparable and not a.dev:
        sys.exit(f"the {backend.name} backend's token counts are not comparable with Bedrock; pass --dev to record anyway")
    dom = load_domain(a.domain)
    _, catalog = load_models()
    m = catalog.get(a.model)
    label = m.label if m else a.model
    price = Price(**m.price) if m and m.price else None
    ids = a.questions or list(dom.questions)
    mgr = RunManager(dom, backend, sandbox_mode=os.environ.get("OSB_SANDBOX"), oracle=Oracle.from_env())
    pair = mgr.pair(a.arms.split(",") if a.arms else None)
    out_dir = DATA_DIR / dom.name / "replays"
    total = 0.0
    for qid in ids:
        if not mgr.runnable(dom.questions[qid]):
            print(f"{qid}: skipped, its answer needs the live checker (OSB_ORACLE_DSN)")
            continue
        run = mgr.start(qid, a.model, arms=pair)
        async for _ in run.stream():
            pass
        if not run.result:
            print(f"{qid}: failed, not recorded ({run.events[-1].get('error')})")
            continue
        arms = run.result["arms"]
        cost = sum(price.cost(x["tokens"]) for x in arms.values()) if price else 0.0
        total += cost
        path = ReplayLibrary.save(out_dir, run, label)
        v = run.result["verdict"]
        x, y = pair
        print(f"{qid}: winner {v['winner']}, tokens {arms[x]['tokens']['total']} / "
              f"{arms[y]['tokens']['total']}, correct {arms[x]['correct']} / {arms[y]['correct']}, "
              f"${cost:.3f} -> {path.name}")
        if cost > a.max_run_cost:
            print(f"stopping: {qid} cost ${cost:.3f}, over the ${a.max_run_cost:.2f} limit per run")
            break
    print(f"total ${total:.2f}")


if __name__ == "__main__":
    asyncio.run(main())
