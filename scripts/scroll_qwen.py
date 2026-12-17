"""AF-only ECG-Scroll replication. Put an unmodified CuCl-2/ECG-Scroll on PYTHONPATH."""
import argparse
import copy
import gzip
import hashlib
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from openai import OpenAI
from ecgscroll import paths, render, tools, chunking
from ecgscroll import run_llm_fc as judge, run_llm_skim as plan

TASKS = ("episode_detection", "burden_quantification")
TIERS = ("signal+dx", "signal")
ARMS = ("planning", "judge", "budget", "memory", "instructions", "partial", "guard",
        "judge_rr", "judge_small", "peak", "finish_guard", "commit")
MODEL = "Qwen3-8B"


def samples(task):
    path = Path(paths.task_path("ecgscroll_lh.jsonl"))
    manifest = json.loads((path.parents[1] / "af-author-30-manifest.json").read_text())
    assert hashlib.sha256(path.read_bytes()).hexdigest() == manifest["task_file_sha256"]
    pool = plan.load_pool(path.name, 30, task)
    assert [r["id"] for r in pool] == [r["tasks"][task] for r in manifest["records"]]
    return pool


def alter(arm, kw, history):
    """Single interventions. No access to record identities or reference labels."""
    system, user = kw["messages"]
    obs = user["content"]
    if arm == "instructions":
        system["content"] = (system["content"].replace("300-1800", "300")
                             .replace("skim (or measure) that peak_range again", "measure that peak_range again")
                             .replace("skim/measure the peak_range", "measure the peak_range"))
        kw["tools"] = copy.deepcopy(kw["tools"])
        skim = kw["tools"][0]["function"]
        skim["description"] = skim["description"].replace("300-1800", "300")
        skim["parameters"]["properties"]["duration"]["description"] = "seconds to skim next (5-300)"
    if arm == "memory" and history:
        user["content"] += "\nPrevious four requested actions (oldest first): " + json.dumps(history[-4:])
    dx_extend = " | CONFIRMED AF (" in obs and "Now EXTEND the boundary:" in obs
    rr_extend = " | CONFIRMED event-like (rr_irregularity" in obs and "Now EXTEND:" in obs
    if arm == "commit" and (dx_extend or (rr_extend and "classify_rhythm" not in system["content"])):
        span = re.search(r"measured \[([\d.]+), ([\d.]+)\]", obs)
        if span:
            user["content"] = obs.split("Now EXTEND")[0] + (
                f"Call write(start={span[1]},end={span[2]}) NOW. The ledger merges touching "
                "intervals. Continue forward after writing instead of probing adjacent windows.")
    if arm == "partial" and "You have confirmed an event" in obs:
        frac = re.search(r'"af_frac": ([\d.]+)', obs)
        if frac and float(frac[1]) < 0.5:
            user["content"] = obs.split(" | You have confirmed")[0] + (
                " | PARTIAL AF: measure smaller sub-windows to locate AF before writing.")
    if arm == "peak" and "check the WHOLE window" in obs:
        span = re.search(r"peak_value=\S+ at \[([\d.]+), ([\d.]+)\]", obs)
        if span:
            user["content"] = re.sub(r"t0=.*?\) to check the WHOLE window",
                                     f"t0={span[1]},t1={span[2]}) to check the peak", obs)


class Audit:
    """Transparent OpenAI client wrapper, including silent skips in the upstream runner."""
    def __init__(self, client, arm, seed, prefix=()):
        self.chat = SimpleNamespace(completions=self)
        self.client, self.arm, self.seed = client, arm, seed
        self.calls, self.history = [], []
        self.prefix = prefix

    def remember(self, item, fn):
        action = item["action"]
        duplicate = self.arm == "guard" and action[0] in ("measure", "write") and action in self.history[-3:]
        premature = self.arm == "finish_guard" and action[0] == "finish" and "stream_end=False" in item["obs"]
        if duplicate or premature:
            fn.name, fn.arguments = "skim", '{"duration":300}'
            item["override"] = ["skim", {"duration": 300}]
        self.history.append(item.get("override", action))

    def create(self, **kw):
        alter(self.arm, kw, self.history)
        if self.seed is not None:
            kw["seed"] = self.seed + len(self.calls)
        obs = kw["messages"][1]["content"]
        item = {"sha256": hashlib.sha256(json.dumps(kw, sort_keys=True).encode()).hexdigest()}
        self.calls.append(item)
        if self.arm not in ("planning", "judge"):
            item["obs"] = obs
        # Only reuse the common prefix. The hash covers model, messages, tools, seed
        # and sampling settings. Upstream consumes just the first tool call.
        index = len(self.calls) - 1
        if index < len(self.prefix):
            prior = self.prefix[index]
            if prior["sha256"] == item["sha256"] and "error" in prior:
                # Match the upstream fallback, including the error text visible next turn.
                item.update(prior, replayed=True)
                raise RuntimeError(prior["error"])
            if prior["sha256"] == item["sha256"] and prior.get("n_tools") == 0 and "error" not in prior:
                item.update(prior, replayed=True)
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[]))])
            if prior["sha256"] == item["sha256"] and "action" in prior and "error" not in prior:
                item.update(prior, replayed=True)
                name, args = item["action"]
                fn = SimpleNamespace(name=name, arguments=json.dumps(args))
                self.remember(item, fn)
                if "override" in item:
                    self.prefix = ()
                msg = SimpleNamespace(tool_calls=[SimpleNamespace(function=fn)])
                return SimpleNamespace(choices=[SimpleNamespace(message=msg)])
            self.prefix = ()
        try:
            r = self.client.chat.completions.create(**kw)
            c = r.choices[0]
            tc = c.message.tool_calls or []
            item.update(finish=c.finish_reason, n_tools=len(tc), tokens=r.usage.completion_tokens)
            if tc:
                fn = tc[0].function
                action = [fn.name, json.loads(fn.arguments or "{}")]
                item["action"] = action
                self.remember(item, fn)
            return r
        except Exception as exc:
            item["error"] = str(exc)[:320]
            raise


def aligned_scan(sample, chunk_s=30, dx=False):
    assert not dx
    env, chunks = original_scan(sample, chunk_s, dx)
    rec, db = sample["record"], sample["pn_dir"]
    fs = render.get_signal(rec, db)[1]
    for c in chunks:
        m = tools.get_rhythm(rec, db, c["t0"], c["t1"], fs, sample.get("lead") or 0)
        c.update(rr_cv=m.get("rr_irregularity"), hr_bpm=m.get("hr_bpm"),
                 strength=m.get("rr_irregularity", 0.0))
    return env, chunks


original_scan = chunking.scan_chunks


def execute(job):
    arm, s, tier, port, dest, seed = job
    if dest.exists():
        return
    start = time.monotonic()
    prefix = ()
    if arm != "planning" and not arm.startswith("judge"):
        prior = dest.parents[3] / "planning" / tier / s["task"] / dest.name
        with gzip.open(prior) as f:
            base = json.load(f)
        assert base["id"] == s["id"] and base["seed"] == seed
        prefix = base["calls"]
    audit = Audit(clients[port], arm, seed, prefix)
    if arm.startswith("judge"):
        batch = 10 if arm == "judge_small" else 60
        result = judge.run_one(s, audit, MODEL, tier=tier, batch=batch, chunk_s=30)
        result["batch"] = batch
    else:
        budget = plan.budget_for(s, 60, skim_max=300) * (2 if arm == "budget" else 1)
        result = plan.run_one(s, audit, MODEL, tier=tier, max_rounds=budget, skim_max=300)
        result["budget"] = budget
        if arm == "budget":
            assert result["trajectory"][:len(prefix)] == base["trajectory"]
    errors = sum("error" in c or c.get("n_tools", 0) == 0 for c in audit.calls)
    result.update(arm=arm, tier=tier, record=s["record"], port=port, seed=seed, calls=audit.calls,
                  errors=errors, elapsed=round(time.monotonic()-start, 2))
    tmp = dest.with_suffix(".tmp")
    with gzip.open(tmp, "wt", compresslevel=2) as f:
        json.dump(result, f, separators=(",", ":"))
    os.replace(tmp, dest)
    print(time.strftime("%T"), arm, tier, s["id"], result["score"], len(audit.calls),
          "errors", errors, "seconds", result["elapsed"], flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--ports", nargs="+", type=int, default=[18505, 18506, 18507])
    p.add_argument("--arms", nargs="+", choices=ARMS, default=["planning", "judge"])
    p.add_argument("--tasks", nargs="+", choices=TASKS, default=TASKS)
    p.add_argument("--tiers", nargs="+", choices=TIERS, default=TIERS)
    p.add_argument("--indices", nargs="+", type=int, default=range(30))
    p.add_argument("--workers", type=int, default=72)
    p.add_argument("--seed", type=int, default=1701)
    args = p.parse_args()
    if "judge_rr" in args.arms:
        assert args.arms == ["judge_rr"] and args.tiers == ["signal"]
        chunking.scan_chunks = aligned_scan
    global clients
    clients = {port: OpenAI(base_url=f"http://127.0.0.1:{port}/v1", api_key="EMPTY",
                            timeout=240, max_retries=2) for port in args.ports}
    pools = {task: samples(task) for task in args.tasks}
    jobs = []
    for i in args.indices:
        for task, records in pools.items():
            s = records[i]
            for tier in args.tiers:
                for arm in args.arms:
                    directory = args.out / arm / tier / task
                    directory.mkdir(parents=True, exist_ok=True)
                    port = args.ports[(i + TASKS.index(task) + TIERS.index(tier)) % len(args.ports)]
                    dest = directory / (s["id"] + ".json.gz")
                    jobs.append((arm, s, tier, port, dest, args.seed + i * 10000))
    print("jobs", len(jobs), "pending", sum(not j[4].exists() for j in jobs), flush=True)
    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(execute, jobs))


if __name__ == "__main__":
    main()
