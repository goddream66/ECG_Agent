"""Sample repeated AF extension turns and capture all tools on seeded regeneration."""
import argparse
import gzip
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scroll_qwen import Audit, MODEL, OpenAI, plan


def inspect_turn(job):
    r, i = job
    prior = r["calls"][i]
    t = r["trajectory"][i]
    audit = Audit(clients[r["port"]], "planning", r["seed"]+i)
    system = plan.system_for(r["task"], r["tier"], r["gold"].get("kind", ""))
    row = dict(id=r["id"], step=i, requested=prior["n_tools"], first=prior["action"])
    try:
        response = audit.create(model=MODEL, messages=[{"role": "system", "content": system},
                                 {"role": "user", "content": t["obs"]}],
                                tools=plan.tools_for(r["tier"]), tool_choice="required",
                                temperature=0.3, max_tokens=256,
                                extra_body={"chat_template_kwargs": {"enable_thinking": False}})
        calls = response.choices[0].message.tool_calls or []
        row["tools"] = [[c.function.name, json.loads(c.function.arguments or "{}")] for c in calls]
        row["matched"] = len(calls) == prior["n_tools"] and row["tools"][0] == prior["action"]
    except Exception as exc:
        row.update(error=str(exc)[:200], matched=False)
    assert audit.calls[0]["sha256"] == prior["sha256"]
    return row


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    args = p.parse_args()
    jobs = []
    for path in sorted((args.out/"planning"/"signal+dx").glob("*/*.gz")):
        with gzip.open(path) as f:
            r = json.load(f)
        indices = [i for i, c in enumerate(r["calls"]) if c.get("n_tools", 0)>1 and
                   " | CONFIRMED AF (" in r["trajectory"][i]["obs"]]
        if len(indices) > 5:
            indices = [indices[round(k*(len(indices)-1)/4)] for k in range(5)]
        jobs.extend((r, i) for i in indices)
    clients = {port: OpenAI(base_url=f"http://127.0.0.1:{port}/v1", api_key="EMPTY",
                            timeout=240) for port in (18505, 18506, 18507)}
    with ThreadPoolExecutor(12) as pool:
        rows = list(pool.map(inspect_turn, jobs))
    print("requests", len(rows), "matching first action and count", sum(r["matched"] for r in rows))
    (args.out/"multicall.json").write_text(json.dumps(rows, indent=2))
