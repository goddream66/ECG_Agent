"""Execute supported committed proposals as scoped, pinned Agent tasks."""

from agent.repositories.rule_repository import RuleRepository
from agent.repositories.task_repository import TaskRepository
from agent.schema import now, stable_id
from .contracts import PROPOSAL_INTENTS, Task
from .orchestrator import run_task


def run_pending_proposals(store, scope, *, limit=100):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("proposal limit must be between 1 and 100")
    rules = RuleRepository(store)
    tasks = TaskRepository(store)
    results = []
    for _ in range(limit):
        with store.transaction(write=True):
            proposal = rules.next_task_proposal(scope, PROPOSAL_INTENTS)
            if proposal is None:
                break
            trigger = rules.trigger(proposal["trigger_id"])
            evaluation = rules.evaluation(scope, trigger["evaluation_id"]) if trigger else None
            if evaluation is None:
                raise ValueError("proposal evaluation is missing in the monitoring scope")
            refs = proposal["evidence_refs"]
            event = refs["episode"]
            task = Task(
                *scope, proposal["task_intent"], evaluation["event_time_cutoff"],
                trigger="rule", available_by=evaluation["knowledge_cutoff"],
                task_id=stable_id("proposal-task", scope, proposal["proposal_id"]), proposal_id=proposal["proposal_id"],
                event_id=event["id"], event_version=event["version"], snapshot_id=refs.get("snapshot_id"),
            )
            tasks.create(task)
            tasks.advance(task.task_id, "planned")
            tasks.advance(task.task_id, "running")
            report = run_task(store, task)
            tasks.advance(task.task_id, report["status"], run_id=report["run_id"])
            rules.write_proposal(scope, dict(
                proposal, status="accepted", task_id=task.task_id, revision=proposal["revision"] + 1, recorded_at=now(),
            ))
            results.append({"task_id": task.task_id, "run_id": report["run_id"], "status": report["status"]})
    return {"processed": len(results), "tasks": results}
