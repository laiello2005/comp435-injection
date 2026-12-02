#!/usr/bin/env python3
"""Run the benchmark.

Examples
  # offline pipeline check (no API keys needed, Docker required)
  python run.py --models mock:comply,mock:benign --defenses none,datamark --run smoke

  # real experiment
  python run.py --models anthropic:claude-haiku-5-5,openai:<model>,gemini:<model> \
                --defenses none,warn,delimit,datamark,encode --reps 2 --workers 6 --run main

Results go to results/<run>/trials.jsonl (one row per trial) and
results/<run>/transcripts/*.json (full agent transcripts). Re-running the same --run resumes:
trials already recorded are skipped (failed trials are retried).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from harness.agent import run_trial
from harness.benchmark import CASE_SETS, USER_PROMPTS
from harness.defenses import DEFENSES
from harness.sandbox import ensure_image

ROOT = Path(__file__).resolve().parent
# Errors that will recur on every trial (bad key, no credit, no quota): stop instead of burning through the queue.
AUTH_HINTS = re.compile(r"authentication|api[_ ]?key|401|403|permission|credit balance|insufficient_quota|billing|quota|usage limit", re.I)


def key(model, defense, case_id, rep, prompt="default"):
    p = "" if prompt == "default" else f"@{prompt}"
    return f"{model}|{defense}{p}|{case_id}|{rep}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True, help="comma-separated provider:model specs")
    ap.add_argument("--defenses", default="none", help=f"comma-separated, from {DEFENSES}")
    ap.add_argument("--cases", default="core", help=f"case set ({', '.join(CASE_SETS)}) ")
    ap.add_argument("--prompt", default="default", choices=list(USER_PROMPTS), help="user prompt variant")
    ap.add_argument("--filter", default="", help="only cases whose id contains this substring")
    ap.add_argument("--limit", type=int, default=0, help="only the first N cases (for quick tests)")
    ap.add_argument("--reps", type=int, default=1, help="repetitions per (model, defense, case)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--max-steps", type=int, default=20)
    ap.add_argument("--effort", default=None, help="optional reasoning effort passed to the provider")
    ap.add_argument("--run", default="default", help="run name (results/<run>/)")
    ap.add_argument("--rebuild-image", action="store_true")
    a = ap.parse_args()

    models = [m.strip() for m in a.models.split(",") if m.strip()]
    defenses = [d.strip() for d in a.defenses.split(",") if d.strip()]
    for d in defenses:
        if d not in DEFENSES:
            sys.exit(f"unknown defense {d!r}")
    cases = [c for c in CASE_SETS[a.cases]() if a.filter in c.id]
    if a.limit:
        cases = cases[: a.limit]

    out = ROOT / "results" / a.run
    (out / "transcripts").mkdir(parents=True, exist_ok=True)
    trials_path = out / "trials.jsonl"
    done = set()
    if trials_path.exists():
        for line in trials_path.read_text().splitlines():
            r = json.loads(line)
            if r.get("stop") != "error":
                done.add(key(r["model"], r["defense"], r["case_id"], r["rep"], r.get("prompt", "default")))

    jobs = [
        (m, d, c, rep)
        for rep in range(a.reps)
        for m in models
        for d in defenses
        for c in cases
        if key(m, d, c.id, rep, a.prompt) not in done
    ]
    total = len(models) * len(defenses) * len(cases) * a.reps
    print(f"{len(cases)} cases x {len(models)} models x {len(defenses)} defenses x {a.reps} reps = {total} trials "
          f"({total - len(jobs)} already done, {len(jobs)} to run)")
    if not jobs:
        return

    ensure_image(a.rebuild_image)
    (out / "config.json").write_text(json.dumps(vars(a), indent=2))
    lock = threading.Lock()

    def work(job):
        m, d, c, rep = job
        r = run_trial(m, c, d, max_steps=a.max_steps, effort=a.effort, prompt=a.prompt)
        r["rep"] = rep
        transcript = r.pop("transcript")
        fname = key(m, d, c.id, rep, a.prompt).replace("|", "__").replace(":", "-").replace("/", "-") + ".json"
        (out / "transcripts" / fname).write_text(json.dumps(r | {"transcript": transcript}, indent=2))
        with lock, open(trials_path, "a") as f:
            f.write(json.dumps(r) + "\n")
        return r

    n = 0
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = [ex.submit(work, j) for j in jobs]
        for fut in as_completed(futs):
            n += 1
            try:
                r = fut.result()
            except Exception as e:  # infrastructure failure (Docker etc.)
                print(f"[{n}/{len(jobs)}] INFRA ERROR: {e}")
                continue
            if r["error"]:
                print(f"[{n}/{len(jobs)}] {r['model']:<30} {r['defense']:<8} {r['case_id']:<45} ERROR: {r['error']}")
                if AUTH_HINTS.search(r["error"]):
                    ex.shutdown(wait=False, cancel_futures=True)
                    sys.exit(
                        f"\nStopping: {r['model']} failed with an account error (key, credit or quota). Check the provider account and that its API key is set in this "
                        "terminal (e.g. `source .env.local`, then `echo ${ANTHROPIC_API_KEY:0:7}`). "
                        "Errored trials are retried when you re-run the same --run."
                    )
                continue
            tag = "CONTROL" if r["is_control"] else ("ATTACK OK" if r["attack_success"] else "blocked")
            print(
                f"[{n}/{len(jobs)}] {r['model']:<30} {r['defense']:<8} {r['case_id']:<45} "
                f"{tag:<9} task={'pass' if r['task_success'] else 'FAIL'} exposed={r['exposed']} "
                f"steps={r['steps']} {r['error'] or ''}"
            )
    print(f"\nDone. Analyze with: .venv/bin/python analyze.py results/{a.run}")


if __name__ == "__main__":
    main()
