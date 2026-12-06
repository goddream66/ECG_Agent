"""Record human feedback against the original evidence run and pinned sources."""

from dataclasses import asdict, dataclass

from agent.repositories.task_repository import REVIEW_COMPLETION_STATES, REVIEW_PENDING_STATES, TaskRepository
from agent.schema import now, stable_id


REVIEW_DECISIONS = ("supported", "not_supported", "inconclusive")
REVIEW_QUEUE_FILTERS = {
    "pending": REVIEW_PENDING_STATES,
    "reviewed": ("reviewed",),
    "follow_up_required": ("follow_up_required",),
    "all": (*REVIEW_PENDING_STATES, *REVIEW_COMPLETION_STATES),
}


@dataclass(frozen=True)
class ReviewFeedback:
    reviewer_id: str
    reviewer_role: str
    reviewer_decision: str
    notes: str | None = None
    action_taken: str | None = None
    follow_up_required: bool = False

    def __post_init__(self):
        if not all(isinstance(value, str) and value.strip() for value in (self.reviewer_id, self.reviewer_role)):
            raise ValueError("reviewer ID and role are required")
        if self.reviewer_decision not in REVIEW_DECISIONS or type(self.follow_up_required) is not bool:
            raise ValueError("invalid review decision or follow-up status")
        if any(value is not None and (not isinstance(value, str) or not value.strip()) for value in (self.notes, self.action_taken)):
            raise ValueError("review notes and actions must be nonempty text when supplied")


class TaskReviewService:
    def __init__(self, store):
        self.store = store
        self.repository = TaskRepository(store)

    def queue(self, scope, *, status, limit):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("review queue limit must be between 1 and 1000")
        if status not in REVIEW_QUEUE_FILTERS:
            raise ValueError("unsupported review queue status")
        return self.repository.review_queue(scope, REVIEW_QUEUE_FILTERS[status], limit)

    def detail(self, scope, task_id):
        with self.store.transaction():
            status, task, run = self._context(scope, task_id)
            return {"task": task, "status": status, "run": run,
                    "transitions": self.repository.task_history(task_id),
                    "reviews": self.repository.review_history(task_id)}

    def submit(self, scope, task_id, expected_revision, feedback):
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("expected review revision must be a nonnegative integer")
        if not isinstance(feedback, ReviewFeedback):
            raise TypeError("a validated review feedback is required")
        fields = asdict(feedback)
        with self.store.transaction(write=True):
            _, task, run = self._context(scope, task_id)
            previous = self.repository.review(task_id)
            revision = previous["review_revision"] if previous else 0
            if revision != expected_revision:
                already_written = self.repository.review(task_id, revision=expected_revision + 1)
                if already_written and already_written["feedback"] == fields:
                    return already_written
                raise ValueError("task review revision changed")
            revision += 1
            feedback_status = "follow_up_required" if feedback.follow_up_required else "reviewed"
            review = {
                "review_id": stable_id("agent-task-review", scope, task_id, revision),
                "task_id": task_id, "review_revision": revision, "run_id": run["run_id"],
                "patient_id": scope[0], "monitoring_context_id": scope[1], "reviewed_at": now(),
                "reviewed_event_id": task.get("event_id"), "reviewed_event_version": task.get("event_version"),
                "reviewed_evidence": {
                    "knowledge_cutoff": run.get("knowledge_cutoff") or task.get("available_by"),
                    "snapshot_id": task.get("snapshot_id"), "delivery_record_id": task.get("delivery_record_id"),
                    "delivery_interruption_id": task.get("delivery_interruption_id"),
                    "source_refs": run.get("evidence", []), "completion_issues": run.get("completion_issues", []),
                },
                "feedback": fields, "resolution_status": feedback_status,
            }
            self.repository.append_review(review)
            self.repository.advance(task_id, feedback_status)
            return review

    def _context(self, scope, task_id):
        context = self.repository.evidence_run(scope, task_id)
        if context is None or context[0] not in REVIEW_QUEUE_FILTERS["all"]:
            raise ValueError("review task is outside the monitoring scope or has no committed evidence run")
        if not context[1].get("definition", {}).get("human_review_required", True):
            raise ValueError("task does not request human review")
        return context
