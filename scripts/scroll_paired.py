"""Queue one-factor experiments only after their matched baseline is on disk."""
import argparse
import gzip
import json
import subprocess
import sys
import time
from pathlib import Path

from scroll_qwen import TASKS, samples

PAIRED = [0, 2, 4, 6, 11, 12, 21, 25]
ARMS = ["budget", "memory", "instructions", "partial", "peak", "guard"]


def jobs(out, extra=False, commit=False):
    script = Path(__file__).with_name("scroll_qwen.py")
    for task in TASKS:
        rows = samples(task)
        for i in (range(len(rows)) if extra else PAIRED):
            filename = rows[i]["id"] + ".json.gz"
            groups = [("planning", "signal+dx", ARMS), ("judge", "signal+dx", ["judge_small"]),
                      ("judge", "signal", ["judge_rr"])]
            if extra:
                groups = [("planning", "signal+dx", ["finish_guard"])]
            if commit:
                groups = [("planning", "signal+dx", ["commit"])]
            for base, tier, arms in groups:
                baseline = out / base / tier / task / filename
                targets = [out / arm / tier / task / filename for arm in arms]
                if all(f.exists() for f in targets):
                    continue
                cmd = [sys.executable, "-u", str(script), "--out", str(out), "--workers", str(len(arms)),
                       "--tiers", tier, "--arms", *arms, "--tasks", task, "--indices", str(i)]
                yield baseline, targets, cmd


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--finish-guard", action="store_true", help="exploratory test on all 30 +dx records")
    p.add_argument("--commit", action="store_true", help="test the post-first-write AF prompt on paired records")
    args = p.parse_args()
    if args.finish_guard and args.commit:
        p.error("choose one exploratory control")
    pending = list(jobs(args.out, args.finish_guard, args.commit))
    active, failed = {}, []
    print("queued", len(pending), flush=True)
    while pending or active:
        for base, (proc, targets) in list(active.items()):
            if proc.poll() is not None:
                if proc.returncode or not all(t.exists() for t in targets):
                    failed.append(str(base))
                del active[base]
        for job in pending.copy():
            if args.finish_guard and len(active) >= 5:
                break
            baseline, targets, cmd = job
            if not baseline.exists():
                continue
            with gzip.open(baseline) as f:
                r = json.load(f)
            if any("error" in c for c in r["calls"]):
                print("Baseline contains logged failures", baseline, flush=True)
            print(time.strftime("%T"), "starting", targets[0].parents[2].name, baseline.name, flush=True)
            active[baseline] = (subprocess.Popen(cmd), targets)
            pending.remove(job)
        if pending or active:
            time.sleep(8)
    print(time.strftime("%T"), "failed", failed, flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
