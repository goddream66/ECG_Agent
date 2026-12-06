"""Deterministic lookup of scoped, versioned cardiac rehabilitation references."""

from copy import deepcopy
from datetime import date
import hashlib
from importlib.resources import files
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit


FIELDS = {
    "scenario": ("supervised_training", "home_training", "exercise_testing", "longitudinal_followup"),
    "phase": ("pre_session", "exercise", "recovery", "followup"),
    "population": ("heart_failure", "other_cardiovascular_disease"),
    "af_status": ("first_observed", "known_af", "confirmed_new_onset"),
}
EVENT_TERMS = {
    "af_suspected": ("疑似房颤", "房颤", "心房颤动", "af", "atrial fibrillation", "rvr"),
    "afl_suspected": ("疑似房扑", "房扑", "心房扑动", "afl", "atrial flutter"),
    "exercise_eligibility": ("训练前", "运动禁忌", "康复适应证", "exercise eligibility", "contraindications"),
    "exercise_intensity": ("运动处方", "运动强度", "exercise intensity", "exercise prescription", "borg"),
}
RETRIEVAL_VERSION = "hf-rehab-lookup-1"


def _normal(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def _contains(text, term):
    if term.isascii():
        return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text) is not None
    return term in text


def _digest(payload):
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _text_fields(row, keys):
    if not isinstance(row, dict) or any(
        not isinstance(row.get(key), str) or not row[key].strip() for key in keys
    ):
        raise ValueError("guideline index has missing or invalid text fields")


def _strings(row, key, default=None):
    values = row.get(key, default)
    if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError(f"guideline index requires a list of strings for {key}")
    return values


class GuidelineIndex:
    def __init__(self, corpus):
        _text_fields(corpus, ("corpus_version",))
        self.version = corpus["corpus_version"]
        self.content_hash = _digest(corpus)
        sources, clauses = corpus.get("sources"), corpus.get("clauses")
        if not isinstance(sources, list) or not sources or not isinstance(clauses, list) or not clauses:
            raise ValueError("guideline index requires sources and clauses")
        self._sources = {}
        for source in sources:
            _text_fields(source, ("guideline_id", "title", "publisher", "document_type", "version",
                                  "published_on", "url"))
            source_id = source["guideline_id"]
            url = urlsplit(source["url"])
            if source_id in self._sources or url.scheme != "https" or not url.hostname:
                raise ValueError("duplicate guideline ID or invalid source URL")
            published = date.fromisoformat(source["published_on"])
            effective = date.fromisoformat(source["effective_from"]) if "effective_from" in source else published
            expires = date.fromisoformat(source["effective_until"]) if "effective_until" in source else None
            if effective < published or expires is not None and expires <= effective:
                raise ValueError("invalid guideline source effective period")
            self._sources[source_id] = dict(source, published_on=published, effective_from=effective,
                                            effective_until=expires, source_metadata_hash=_digest(source))
        lineage_enabled = any(set(source) & {"effective_from", "effective_until", "supersedes"} for source in sources)
        self.retrieval_version = "hf-rehab-lookup-2" if lineage_enabled else RETRIEVAL_VERSION
        for source_id, source in self._sources.items():
            predecessor_id = source.get("supersedes")
            if predecessor_id is None:
                continue
            predecessor = self._sources.get(predecessor_id)
            if (predecessor is None or predecessor["effective_from"] >= source["effective_from"]
                    or predecessor["publisher"] != source["publisher"]):
                raise ValueError(f"invalid predecessor for guideline source {source_id}")

        self._clauses = {}
        for clause in clauses:
            _text_fields(clause, ("clause_id", "guideline_id", "locator", "summary", "review_status"))
            clause_id = clause["clause_id"]
            if clause_id in self._clauses or clause["guideline_id"] not in self._sources:
                raise ValueError("duplicate clause ID or unknown guideline source")
            if clause["review_status"] not in ("draft", "source_verified", "approved"):
                raise ValueError("invalid guideline clause review status")
            events = _strings(clause, "event_types")
            if not events or set(events) - EVENT_TERMS.keys():
                raise ValueError("guideline clause has unknown or missing event types")
            for key in ("keywords", "exceptions", "conflicts_with"):
                _strings(clause, key, [])
            scope = clause.get("scope")
            if not isinstance(scope, dict) or set(scope) - FIELDS.keys():
                raise ValueError("guideline clause has invalid scope fields")
            for field in scope:
                allowed = _strings(scope, field)
                if not allowed or set(allowed) - set(FIELDS[field]):
                    raise ValueError(f"invalid scope for {field}")
            self._clauses[clause_id] = deepcopy(clause)
        for clause_id, clause in self._clauses.items():
            for other in clause.get("conflicts_with", []):
                if other == clause_id or other not in self._clauses:
                    raise ValueError("invalid guideline conflict reference")

    @classmethod
    def load(cls, path=None):
        resource = Path(path) if path is not None else files(__package__).joinpath("hf_rehab_v1.json")
        return cls(json.loads(resource.read_text(encoding="utf-8-sig")))

    def lookup(self, *, as_of, query="", event_type=None, scenario=None, phase=None,
               population=None, af_status=None, limit=5, corpus_version=None):
        """Resolve references only from reviewed entries published by the chosen date."""
        if type(as_of) is not date:
            raise ValueError("as_of must be a date")
        if corpus_version is not None and corpus_version != self.version:
            raise ValueError("requested corpus version does not match the loaded corpus")
        if type(limit) is not int or not 1 <= limit <= 25:
            raise ValueError("limit must be between 1 and 25")
        if not isinstance(query, str) or (not query.strip() and event_type is None):
            raise ValueError("provide a search query or event type")
        context = {"scenario": scenario, "phase": phase, "population": population, "af_status": af_status}
        for key, value in context.items():
            if value is not None and value != "unknown" and value not in FIELDS[key]:
                raise ValueError(f"invalid {key}")
            if value == "unknown":
                context[key] = None
        if event_type is not None and (not isinstance(event_type, str) or event_type not in EVENT_TERMS):
            raise ValueError("invalid event_type")

        text = _normal(query)
        topics = {event_type} if event_type else {
            event for event, terms in EVENT_TERMS.items() if any(_contains(text, term) for term in terms)
        }
        reviewed_sources = {clause["guideline_id"] for clause in self._clauses.values()
                            if clause["review_status"] != "draft"}
        superseded = {source["supersedes"] for identity, source in self._sources.items()
                      if identity in reviewed_sources and source.get("supersedes") and source["effective_from"] <= as_of}
        matches = []
        for clause in self._clauses.values():
            source = self._sources[clause["guideline_id"]]
            if (clause["review_status"] == "draft" or source["effective_from"] > as_of
                    or source["effective_until"] is not None and source["effective_until"] <= as_of
                    or clause["guideline_id"] in superseded
                    or not topics.intersection(clause["event_types"])):
                continue
            scope = clause["scope"]
            if any(context[key] is not None and context[key] not in allowed for key, allowed in scope.items()):
                continue
            missing = sorted(key for key in scope if context[key] is None)
            assumptions = {key: scope[key] for key in missing}
            score = sum(_contains(text, term) for term in {_normal(word) for word in clause.get("keywords", [])})
            reference = {
                "clause_id": clause["clause_id"], "guideline_id": clause["guideline_id"],
                "title": source["title"], "publisher": source["publisher"],
                "document_type": source["document_type"], "source_version": source["version"],
                "source_metadata_hash": source["source_metadata_hash"], "clause_hash": _digest(clause),
                "published_on": source["published_on"].isoformat(), "url": source["url"],
                "locator": clause["locator"], "summary": clause["summary"],
                "review_status": clause["review_status"], "scope": scope,
                "exceptions": clause.get("exceptions", []),
                "status": "context_missing" if missing else "applicable",
                "missing_context": assumptions,
                "matched_context": {key: context[key] for key in scope if key not in assumptions},
            }
            if self.retrieval_version != RETRIEVAL_VERSION:
                reference.update(effective_from=source["effective_from"].isoformat(),
                                 effective_until=source["effective_until"].isoformat() if source["effective_until"] else None,
                                 supersedes_guideline_id=source.get("supersedes"))
            matches.append(((len(missing), -score, -len(scope), clause["clause_id"]), reference))

        matches.sort(key=lambda item: item[0])
        references = [reference for _, reference in matches]
        applicable = {ref["clause_id"]: ref for ref in references if ref["status"] == "applicable"}
        pairs = sorted({
            tuple(sorted((key, other)))
            for key in applicable
            for other in self._clauses[key].get("conflicts_with", [])
            if other in applicable
        })
        status = ("source_conflict" if pairs else "applicable" if applicable else
                  "context_missing" if references else "no_match")
        return {
            "status": status,
            "reason": {
                "source_conflict": "curated_references_conflict",
                "applicable": "reference_scope_matched",
                "context_missing": "reference_requires_more_context",
                "no_match": "no_reference_matches_topic_scope_and_date" if topics else "unrecognized_topic",
            }[status],
            "corpus_version": self.version, "corpus_hash": self.content_hash,
            "retrieval_version": self.retrieval_version, "as_of": as_of.isoformat(),
            "event_types": sorted(topics), "context": context, "match_count": len(references),
            "references": deepcopy(references[:limit]),
            "conflicts": deepcopy([[applicable[first], applicable[second]] for first, second in pairs]),
        }

