"""Screen committed measurements and publish scoped rhythm revisions."""

from collections import Counter
import json

from agent.processing.observations import RhythmObservation
from agent.processing.rr_rhythm import UNAVAILABLE, rr_observation
from agent.repositories.af_repository import AFRepository, import_observation
from agent.repositories.projection_repository import ProjectionRepository
from agent.schema import now, stable_id


FUSION_POLICIES = ("or", "or-valid-negative", "and", "model-first")


def measurement_at(store, scope, window, cutoff, source):
    repository = ProjectionRepository(store)
    if source == "effective":
        observation = repository.effective_observation(scope, window["window_id"], cutoff)
    else:
        native = repository.evidence_id("ecg_observation", window["window_id"], window["analyzer_version"])
        observation = repository.observation(scope, native, window["window_id"], window["end"], cutoff)
    if observation is not None:
        return observation["payload"], observation["object_id"], observation["availability_time"]
    return window["measurement"], None, window.get("available_at", window["processed_at"])


def commit_rr(store, scope, window, profile, source, cutoff):
    measurement, source_id, available_at = measurement_at(store, scope, window, cutoff, source)
    if available_at > now():
        raise ValueError("RR screening cannot publish before its measurement is available")
    prior = next((row for row in AFRepository(store).rhythm_versions(window["window_id"])
                  if row["producer"] == profile.producer(source)), None)
    observation = rr_observation(window, measurement, source_id, available_at, profile, source,
                                 supersedes=prior["observation_id"] if prior else None)
    if prior and prior["observation_id"] == observation.observation_id:
        return False, observation
    if prior and prior["provenance"]["measurement_source_available_at"] > available_at:
        return False, RhythmObservation(**{key: value for key, value in prior.items() if key != "available_at"})
    return import_observation(store, scope, observation), observation


def screen_stream(store, scope, profile, *, source="native", until="~", window_id=None):
    cutoff = now()
    counts = Counter()
    after = ""
    while True:
        with store.transaction(write=True):
            if window_id:
                row = store.window(window_id)
                if row is None or (row["patient"], row["stream"]) != scope or row["end"] > until:
                    raise ValueError("source window is outside the screening scope or time")
                rows = [row]
            else:
                rows = store.screening_windows(scope, after=after, until=until, available_by=cutoff)
            for row in rows:
                window = json.loads(row["body"])
                if row["processed"] > cutoff:
                    raise ValueError("source window is not yet available")
                added, observation = commit_rr(store, scope, window, profile, source, cutoff)
                counts["published" if added else "unchanged"] += 1
                counts[observation.label or observation.status] += 1
                after = row["end"]
        if window_id or not rows:
            return {"producer": profile.producer(source), "producer_version": profile.version,
                    "counts": dict(counts), "measurement_source": source}


def model_branch(observation, threshold):
    if not observation or observation["status"] != "success" or observation["quality"] != "usable":
        return UNAVAILABLE
    if observation["score_semantics"] != "af_logit" or observation["score"] is None:
        return UNAVAILABLE
    return "AF_suspected" if observation["score"] >= threshold else "non_AF_or_other"


def fuse_labels(*labels):
    if "AF_suspected" in labels:
        return "AF_suspected"
    if "indeterminate" in labels:
        return "indeterminate"
    if "non_AF_or_other" in labels:
        return "non_AF_or_other"
    return UNAVAILABLE


def fusion_label(rr, model, policy):
    if policy == "or":
        return fuse_labels(rr, model)
    positive, negative = "AF_suspected", "non_AF_or_other"
    if policy == "or-valid-negative":
        if positive in (rr, model):
            return positive
        return negative if negative in (rr, model) else fuse_labels(rr, model)
    if policy == "and":
        if negative in (rr, model):
            return negative
        if rr == model == positive:
            return positive
        return UNAVAILABLE if rr == model == UNAVAILABLE else "indeterminate"
    if policy == "model-first":
        return model if model in (positive, negative) else rr
    raise ValueError("unknown AF fusion policy")


def fusion_identity(rr_producer, model_producer, model_version, threshold, policy="or"):
    if policy not in FUSION_POLICIES:
        raise ValueError("unknown AF fusion policy")
    version = stable_id(f"rr-ecgfounder-{policy}-1", rr_producer, model_producer, model_version, threshold)
    return f"rr-ecgfounder-{policy}:{version}", version


def commit_fusion(store, scope, window, rr, model, *, producer, version, threshold, policy="or"):
    """Publish the configured fusion after both branch decisions are committed."""
    rr_label = rr.get("label") if rr["status"] == "success" else UNAVAILABLE
    model_label = model_branch(model, threshold)
    label = fusion_label(rr_label, model_label, policy)
    branch_ids = [rr["observation_id"], model["observation_id"]]
    prior = next((row for row in AFRepository(store).rhythm_versions(window["window_id"])
                  if row["producer"] == producer), None)
    identity = stable_id(producer, branch_ids)
    observation = RhythmObservation(
        identity, window["window_id"], producer, version, "unknown" if label == UNAVAILABLE else "usable",
        label=label, supersedes=prior["observation_id"] if prior else None,
        required_input_end_sample=max(window["sample_end"], model.get("required_input_end_sample") or 0),
        provenance={
            "reason": ("both_branches_unavailable" if label == UNAVAILABLE else
                       "frozen_or_rule" if policy == "or" else f"frozen_{policy}_rule"),
            **({"fusion_policy": policy} if policy != "or" else {}),
            "model_logit_threshold": threshold,
            "conflict": {rr_label, model_label} == {"AF_suspected", "non_AF_or_other"},
            "branches": [{"observation_id": branch["observation_id"], "label": result,
                          "available_at": branch["available_at"], "producer": branch["producer"],
                          "producer_version": branch["producer_version"]}
                         for branch, result in ((rr, rr_label), (model, model_label))],
        },
    )
    if prior and prior["observation_id"] == identity:
        return False, observation
    return import_observation(store, scope, observation), observation
