"""Replay failed Planning requests in place. This is a tool-format test, not an episode rescore."""
import argparse
import gzip
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scroll_qwen import Audit, MODEL, OpenAI, plan


def run(job):
    r, i = job
    source = r["calls"][i]
    kw = dict(model=MODEL, tools=plan.tools_for(r["tier"]), tool_choice="required",
              temperature=0.3, extra_body={"chat_template_kwargs": {"enable_thinking": False}},
              messages=[{"role": "system", "content": plan.system_for(
                  r["task"], r["tier"], r["gold"].get("kind", ""))},
                        {"role": "user", "content": r["trajectory"][i]["obs"]}])
    row = dict(id=r["id"], tier=r["tier"], step=i, original=source)
    for limit in (256, 1024):
        client = Audit(clients[r["port"]], "planning", r["seed"]+i)
        try:
            client.create(**kw, max_tokens=limit)
        except Exception:
            if not client.calls or "error" not in client.calls[0]:
                raise
        item = client.calls[0]
        if limit == 256:
            assert item["sha256"] == source["sha256"]
        row[str(limit)] = item
    print(r["id"], r["tier"], i, row["256"].get("n_tools", 0), row["1024"].get("n_tools", 0),
          flush=True)
    return row


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    args = p.parse_args()
    jobs = []
    for path in sorted((args.out/"planning").glob("*/*/*.gz")):
        with gzip.open(path) as f:
            r = json.load(f)
        jobs.extend((r, i) for i, c in enumerate(r["calls"])
                    if "error" in c or not c.get("n_tools") or c.get("finish") == "length")
    clients = {r["port"]: OpenAI(base_url=f"http://127.0.0.1:{r['port']}/v1", api_key="EMPTY",
                                 timeout=240) for r, _ in jobs}
    with ThreadPoolExecutor(12) as ex:
        results = list(ex.map(run, jobs))
    (args.out/"probe.json").write_text(json.dumps(results, indent=2))
