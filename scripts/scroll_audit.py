"""Offline controls for scripts/scroll_qwen.py. Only the 'fixed' command reads signals."""
import argparse
import gzip
import json
import math
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import mean
from itertools import groupby

from ecgscroll import chunking, tools, verify
from ecgscroll.stream import _merge
from scroll_qwen import TASKS, samples, aligned_scan


def score(s, spans):
    p = chunking.assemble_answer(s, sorted(spans), [])
    return verify.score(s["verifier"], p, s["answer"])


def oracle(s, seconds):
    flags = []
    for i in range(math.ceil(s["t1"] / seconds)):
        b = min((i+1)*seconds, s["t1"])
        a = max(0, b-seconds)
        d = tools.classify_rhythm(s["record"], s["pn_dir"], a, b)
        if d["dominant_rhythm"] == "AF":
            flags.append([round(a, 1), round(b, 1)])
    return flags


def fixed(job):
    e, b, out = job
    path = out / (e["id"]+".json")
    if path.exists():
        return
    flags = {f"dx{secs}": oracle(e, secs) for secs in (10, 30, 300)}
    for name, scan in [("caliper", chunking.scan_chunks), ("xqrs", aligned_scan)]:
        _, chunks = scan(e)
        for threshold in (0.15, 0.20):
            flags[name+str(threshold)] = [[c["t0"], c["t1"]] for c in chunks
                                           if c["strength"] > threshold]
    metrics = {s["task"]: {k: score(s, v) for k, v in flags.items()} for s in (e, b)}
    path.write_text(json.dumps({"scores": metrics, "flags": flags, "record": e["record"]}))
    print(path.name, flush=True)


def union_len(spans):
    return sum(b-a for a, b in _merge(spans))


def planning(r, s, flags):
    t = r["trajectory"]
    ops = [v["info"] for v in t]
    scans = [v["skimmed_s"] for v in ops if "skimmed_s" in v]
    measurements = [v for v in ops if "measured_s" in v]
    longest = max((sum(1 for _ in group) for measuring, group in
                   groupby(ops, lambda v: "measured_s" in v) if measuring), default=0)
    cue = " | CONFIRMED AF (" if r["tier"] == "signal+dx" else " | CONFIRMED event-like (rr_irregularity"
    extend = [(u, c) for u, c in zip(t, r["calls"]) if cue in u["obs"] and "Now EXTEND" in u["obs"]]
    intervals = [v["measured_s"] for v in measurements]
    hits = [v["measured_s"] for v in measurements
            if v["measurement"].get("dominant_rhythm") == "AF"]
    writes = [v["written"] for v in ops if "written" in v]
    valid = [w["interval"] for w in writes if 0 <= w["interval"][0] < w["interval"][1] <= w["t_recorded"]]
    written_union = _merge(valid)
    hit_union = _merge(hits)
    covered_hits = sum(max(0, min(b, d)-max(a, c)) for a, b in hit_union for c, d in written_union)
    consecutive = sum(a.get("measured_s") is not None and a.get("measured_s") == b.get("measured_s")
                      and a["tool"] == b["tool"] for a, b in zip(ops, ops[1:]))
    end = max([b for a, b in scans] + [0])
    total = s["t1"]
    result = dict(coverage=end/total, measured=union_len(intervals)/total, complete=int(end >= total-.1),
                  budget_hit=int(len(t) == r["budget"] and t[-1]["req_name"] != "finish"),
                  finish=int(t[-1]["req_name"] == "finish"), scans=len(scans),
                  clipped=sum((v["req_args"] or {}).get("duration", 0) > 300 for v in t),
                  measures=len(intervals), repeats=len(intervals)-len(set(map(tuple, intervals))),
                  dx_calls=sum(v["tool"] == "classify_rhythm" for v in measurements),
                  dx_pos=len(hits), writes=len(writes), invalid_writes=len(writes)-len(valid),
                  max_run=longest, run_20=int(longest >= 20), extend=len(extend),
                  extend_measure=sum(u["req_name"] == "measure" for u, _ in extend),
                  extend_multi=sum(c.get("n_tools", 0)>1 for _, c in extend),
                  extend_write=sum(u["req_name"] == "write" for u, _ in extend),
                  consecutive=consecutive, positive_seconds=union_len(hits), committed_seconds=covered_hits,
                  zero_with_hits=int(bool(hits) and not valid), written_seconds=union_len(valid),
                  free_if_full=r["budget"]-math.ceil(total/300),
                  early_finish=int(t[-1]["req_name"] == "finish" and end < total-.1),
                  replayed=sum(bool(c.get("replayed")) for c in r["calls"]),
                  nonempty=int(len(writes) > 0), valid_score=score(s, valid),
                  partial=sum("You have confirmed an event" in v["obs"] and
                              '"dominant_rhythm": "sinus"' in v["obs"] for v in t),
                  overrides=sum("override" in c for c in r["calls"]))
    if r["tier"] == "signal+dx":
        result["commit_measured"] = score(s, hits)
        result["auto_add"] = score(s, valid+hits)
        result["scan_label"] = score(s, [iv for iv in scans if tools.classify_rhythm(
            s["record"], s["pn_dir"], *iv)["dominant_rhythm"] == "AF"])
        if flags:
            measured_union = _merge(intervals)
            result["prefix_30"] = score(s, [iv for iv in flags["dx30"] if iv[1] <= end])
            result["measured_30"] = score(s, [iv for iv in flags["dx30"]
                                                if any(a <= iv[0] and iv[1] <= b for a,b in measured_union)])
    return result


def judging(r, s, flags):
    batch = r["batch"]
    valid = set()
    stray = 0
    for j, c in enumerate(r["calls"]):
        for idx in c.get("action", ["", {}])[1].get("indices", []):
            if j*batch <= idx < min((j+1)*batch, r["n_chunks"]):
                valid.add(idx)
            else:
                stray += 1
    def span(i):
        end = min((i+1)*30, s["t1"])
        return [round(max(end-30, 0), 1), round(end, 1)]
    spans = [span(i) for i in sorted(valid)]
    metrics = dict(stray=stray, flagged=r["n_flagged"], in_batch_score=score(s, spans))
    if flags and r["tier"] == "signal+dx":
        ref = set(map(tuple, flags["dx30"]))
        pred = set(map(tuple, r["flagged_intervals"]))
        metrics.update(tp=len(ref & pred), fp=len(pred-ref), fn=len(ref-pred))
    if s["task"] == TASKS[0]:
        for key, step in [("chunk", 1), ("batch", batch)]:
            w = [{"interval": span(i), "t_recorded": min((i//step+1)*step*30, s["t1"])}
                 for i in sorted(valid)]
            latency = verify.detection_latency(s["answer"]["intervals"], w)
            metrics[key+"_sum"] = (latency["mean_latency_s"] or 0)*latency["detected"]
            metrics[key+"_hits"] = latency["detected"]
    return metrics


def analyze(out, selected):
    groups = defaultdict(dict)
    pools = {s["id"]: s for task in TASKS for s in samples(task)}
    flags = {}
    for file in (out/"fixed").glob("*.json"):
        data = json.loads(file.read_text())
        if data["record"] not in selected:
            continue
        flags[data["record"]] = data["flags"]
        for task, scores in data["scores"].items():
            groups[("fixed", "both", task)][data["record"]] = scores
    for file in sorted(out.glob("*/*/*/*.json.gz")):
        with gzip.open(file) as f:
            r = json.load(f)
        rec = r["record"]
        if rec not in selected:
            continue
        s = pools[r["id"]]
        fn = judging if r["arm"].startswith("judge") else planning
        row = fn(r, s, flags.get(rec))
        row.update(score=r["score"], empty=score(s, []), calls=len(r["calls"]), errors=r["errors"],
                   multi=sum(c.get("n_tools", 0)>1 for c in r["calls"]),
                   length=sum(c.get("finish") == "length" for c in r["calls"]))
        groups[(r["arm"], r["tier"], r["task"])][rec] = row
    report = {}
    for key, group in sorted(groups.items()):
        arm, tier, task = key
        summary = {"n": len(group)}
        for name in next(iter(group.values())):
            values = [r[name] for r in group.values() if name in r]
            if len(values) != len(group):
                continue
            summary[name] = round(mean(values), 6) if (arm == "fixed" or name in {
                "score", "coverage", "measured", "max_run", "valid_score", "commit_measured", "scan_label",
                "auto_add", "prefix_30", "measured_30", "empty", "in_batch_score"}) else round(sum(values), 4)
        baseline = "judge" if arm.startswith("judge") else "planning"
        if arm not in ("fixed", baseline):
            base = groups.get((baseline, tier, task), {})
            diff = [r["score"]-base[i]["score"] for i, r in group.items() if i in base]
            if diff:
                summary.update(pairs=len(diff), delta=round(mean(diff), 6),
                               wins=sum(d>0 for d in diff), losses=sum(d<0 for d in diff))
        if summary.get("batch_hits"):
            for k in ("batch", "chunk"):
                summary[k+"_seconds"] = round(summary[k+"_sum"]/summary[k+"_hits"], 3)
        label = "/".join(key)
        print(label, json.dumps(summary), flush=True)
        report[label] = {"summary": summary, "records": group}
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--fixed", action="store_true")
    p.add_argument("--report", type=Path)
    p.add_argument("--indices", type=int, nargs="+", default=range(30))
    args = p.parse_args()
    episode, burden = map(samples, TASKS)
    if args.fixed:
        folder = args.out / "fixed"
        folder.mkdir(exist_ok=True, parents=True)
        with ProcessPoolExecutor(10) as ex:
            list(ex.map(fixed, [(episode[i], burden[i], folder) for i in args.indices]))
    result = analyze(args.out, {episode[i]["record"] for i in args.indices})
    if args.report:
        args.report.write_text(json.dumps(result, indent=2))
