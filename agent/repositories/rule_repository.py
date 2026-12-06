"""Transactional persistence for rule evaluations, triggers, and proposals."""

import json

from agent.schema import encode, stable_id


DDL = """
CREATE TABLE IF NOT EXISTS rule_sets (
    rule_set_id TEXT NOT NULL, version TEXT NOT NULL, content_hash TEXT NOT NULL,
    PRIMARY KEY(rule_set_id,version)
);
CREATE TABLE IF NOT EXISTS rule_evaluations (
    id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL,
    rule_set_key TEXT NOT NULL, source_id TEXT NOT NULL, body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rule_evaluation_scope ON rule_evaluations(patient,stream,rule_set_key);
CREATE TABLE IF NOT EXISTS rule_processed_inputs (
    rule_set_key TEXT NOT NULL, source_type TEXT NOT NULL, source_id TEXT NOT NULL,
    PRIMARY KEY(rule_set_key,source_type,source_id)
);
CREATE TABLE IF NOT EXISTS rule_trigger_versions (
    trigger_id TEXT NOT NULL, revision INTEGER NOT NULL, patient TEXT NOT NULL,
    stream TEXT NOT NULL, scope_key TEXT NOT NULL, subject_id TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(trigger_id,revision)
);
CREATE INDEX IF NOT EXISTS rule_trigger_subject ON rule_trigger_versions(patient,stream,scope_key,subject_id);
CREATE TABLE IF NOT EXISTS rule_proposal_versions (
    proposal_id TEXT NOT NULL, revision INTEGER NOT NULL, trigger_id TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(proposal_id,revision)
);
CREATE INDEX IF NOT EXISTS rule_proposal_trigger ON rule_proposal_versions(trigger_id);
CREATE TABLE IF NOT EXISTS rule_outbox (
    id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL, body TEXT NOT NULL
);
"""


class RuleRepository:
    def __init__(self, store):
        self.db = store.db

    def bind(self, profile):
        key = (profile.rule_set_id, profile.version)
        self.db.execute("INSERT OR IGNORE INTO rule_sets VALUES (?,?,?)", (*key, profile.content_hash))
        row = self.db.execute("SELECT content_hash FROM rule_sets WHERE rule_set_id=? AND version=?", key).fetchone()
        if row["content_hash"] != profile.content_hash:
            raise ValueError("rule set content changed without a new version")

    def pending(self, scope, key, sources, *, available_by="~", delivery_record=None):
        records = []
        if "event_lifecycle" in sources:
            # Replay workspaces can contain versions written before the lifecycle outbox existed.
            self.db.execute(
                """INSERT OR IGNORE INTO af_lifecycle_outbox(event_id,event_version)
                   SELECT event_id,version FROM af_episode_versions WHERE patient=? AND stream=?""", scope,
            )
            records.extend(dict(row) for row in self.db.execute(
                """SELECT 'event_lifecycle' source_type, v.event_id || ':' || v.version AS id,
                          v.body, v.available_at AS time FROM af_lifecycle_outbox o
                   JOIN af_episode_versions v ON v.event_id=o.event_id AND v.version=o.event_version
                   WHERE v.patient=? AND v.stream=? AND NOT EXISTS (
                      SELECT 1 FROM rule_processed_inputs r WHERE r.rule_set_key=?
                      AND r.source_type='event_lifecycle' AND r.source_id=v.event_id || ':' || v.version
                   ) ORDER BY v.available_at, v.event_id, v.version LIMIT 100""", (*scope, key),
            ))
        if "operational_event" in sources:
            records.extend(dict(row) for row in self.db.execute(
                """SELECT 'operational_event' source_type, h.event_id || ':' || h.event_version AS id,
                          json_object('event_id',h.event_id,'event_version',h.event_version,
                                      'decision_watermark',w.end) AS body, w.processed AS time
                   FROM operational_event_outbox o JOIN event_history h
                     ON h.event_id=o.event_id AND h.event_version=o.event_version
                   JOIN windows w ON w.id=h.window_id
                   WHERE w.patient=? AND w.stream=? AND NOT EXISTS (
                      SELECT 1 FROM rule_processed_inputs r WHERE r.rule_set_key=?
                      AND r.source_type='operational_event' AND r.source_id=h.event_id || ':' || h.event_version
                   ) ORDER BY w.processed, h.event_id, h.event_version LIMIT 100""", (*scope, key),
            ))
        if "specialty_event" in sources:
            records.extend(dict(row) for row in self.db.execute(
                """SELECT 'specialty_event' source_type, v.event_id || ':' || v.version AS id,
                          json_object('event_id',v.event_id,'event_version',v.version,
                                      'decision_watermark',v.decision_watermark) AS body, v.available_at AS time
                   FROM specialty_events v WHERE v.patient=? AND v.stream=? AND v.alert_enabled=1 AND v.available_at<=?
                     AND NOT EXISTS (
                        SELECT 1 FROM rule_processed_inputs r WHERE r.rule_set_key=?
                        AND r.source_type='specialty_event' AND r.source_id=v.event_id || ':' || v.version
                     ) ORDER BY v.available_at, v.event_id, v.version LIMIT 100""", (*scope, available_by, key),
            ))
        if "state_updated" in sources:
            records.extend(dict(row) for row in self.db.execute(
                """SELECT 'state_updated' source_type, o.id, s.body, o.created_at AS time
                   FROM outbox_events o JOIN state_snapshots s ON s.id=o.snapshot_id
                   WHERE o.patient=? AND o.stream=? AND NOT EXISTS (
                      SELECT 1 FROM rule_processed_inputs r WHERE r.rule_set_key=?
                      AND r.source_type='state_updated' AND r.source_id=o.id
                   ) ORDER BY o.created_at, o.id LIMIT 100""", (*scope, key),
            ))
        if "waveform_delivery" in sources:
            records.extend(dict(row) for row in self.db.execute(
                """SELECT 'waveform_delivery' source_type, i.interruption_id AS id,
                          json_object('interruption_id',i.interruption_id,'record_id',i.record) AS body,
                          i.detected_at AS time
                   FROM waveform_delivery_interruptions i
                   WHERE i.patient=? AND i.stream=? AND i.detected_at<=?
                     AND (? IS NULL OR i.record=?) AND NOT EXISTS (
                      SELECT 1 FROM rule_processed_inputs r WHERE r.rule_set_key=?
                      AND r.source_type='waveform_delivery' AND r.source_id=i.interruption_id
                   ) ORDER BY i.detected_at,i.interruption_id LIMIT 100""",
                (*scope, available_by, delivery_record, delivery_record, key),
            ))
        return sorted(records, key=lambda row: (row["time"], row["source_type"], row["id"]))

    def write_evaluation(self, scope, key, source_id, evaluation):
        self.db.execute("INSERT INTO rule_evaluations VALUES (?,?,?,?,?,?)", (
            evaluation["evaluation_id"], *scope, key, source_id, encode(evaluation),
        ))

    def evaluation(self, scope, evaluation_id):
        row = self.db.execute(
            "SELECT body FROM rule_evaluations WHERE patient=? AND stream=? AND id=?", (*scope, evaluation_id),
        ).fetchone()
        return json.loads(row["body"]) if row else None

    def next_task_proposal(self, scope, episode_intents, *, delivery_intent=None):
        row = self.db.execute(
            """WITH scoped AS (
                   SELECT p.body,p.proposal_id,row_number() OVER (
                       PARTITION BY p.proposal_id ORDER BY p.revision DESC
                   ) AS rank
                   FROM rule_proposal_versions p
                   WHERE EXISTS (SELECT 1 FROM rule_trigger_versions t WHERE t.patient=? AND t.stream=?
                                 AND t.trigger_id=p.trigger_id)
               )
               SELECT body FROM scoped WHERE rank=1 AND json_extract(body,'$.status')='pending'
                 AND json_extract(body,'$.proposal_type') IN ('create_agent_task','request_data_quality_review','request_human_review')
                 AND ((json_extract(body,'$.task_intent') IN (SELECT value FROM json_each(?))
                           AND json_extract(body,'$.evidence_refs.episode.id') IS NOT NULL)
                      OR (json_extract(body,'$.task_intent')=?
                           AND json_extract(body,'$.evidence_refs.delivery_interruption.id') IS NOT NULL))
               ORDER BY json_extract(body,'$.recorded_at'),proposal_id LIMIT 1""",
            (*scope, encode(sorted(episode_intents)), delivery_intent),
        ).fetchone()
        return json.loads(row["body"]) if row else None

    def trigger(self, trigger_id):
        row = self.db.execute(
            "SELECT body FROM rule_trigger_versions WHERE trigger_id=? ORDER BY revision DESC LIMIT 1", (trigger_id,),
        ).fetchone()
        return json.loads(row["body"]) if row else None

    def alert_triggers(self, scope, trigger_id, available_by):
        rows = self.db.execute(
            """SELECT body FROM rule_trigger_versions WHERE patient=? AND stream=? AND trigger_id=?
               AND json_extract(body,'$.status')='open' AND json_extract(body,'$.recorded_at')<=?
               ORDER BY revision DESC""", (*scope, trigger_id, available_by),
        )
        return (json.loads(row["body"]) for row in rows)

    def triggers_for_subject(self, scope, key, subject_id):
        rows = self.db.execute(
            """WITH latest AS (
                   SELECT body,row_number() OVER (PARTITION BY trigger_id ORDER BY revision DESC) rn
                   FROM rule_trigger_versions WHERE patient=? AND stream=? AND scope_key=? AND subject_id=?
               ) SELECT body FROM latest WHERE rn=1""", (*scope, key, subject_id),
        )
        return [json.loads(row["body"]) for row in rows]

    def write_trigger(self, scope, key, trigger):
        self.db.execute("INSERT INTO rule_trigger_versions VALUES (?,?,?,?,?,?,?)", (
            trigger["trigger_id"], trigger["revision"], *scope, key, trigger["subject_id"], encode(trigger),
        ))
        self.outbox(scope, "rule.trigger.updated", trigger["trigger_id"], trigger["revision"])

    def proposal(self, trigger_id):
        row = self.db.execute(
            "SELECT body FROM rule_proposal_versions WHERE trigger_id=? ORDER BY revision DESC LIMIT 1",
            (trigger_id,),
        ).fetchone()
        return json.loads(row["body"]) if row else None

    def write_proposal(self, scope, proposal):
        self.db.execute("INSERT INTO rule_proposal_versions VALUES (?,?,?,?)", (
            proposal["proposal_id"], proposal["revision"], proposal["trigger_id"], encode(proposal),
        ))
        self.outbox(scope, "rule.proposal.updated", proposal["proposal_id"], proposal["revision"])

    def outbox(self, scope, kind, object_id, revision):
        event_id = stable_id(kind, object_id, revision)
        self.db.execute("INSERT INTO rule_outbox VALUES (?,?,?,?)", (
            event_id, *scope, encode({"outbox_id": event_id, "type": kind, "object_id": object_id, "revision": revision}),
        ))

    def acknowledge(self, key, source):
        self.db.execute("INSERT INTO rule_processed_inputs VALUES (?,?,?)", (key, source["source_type"], source["id"]))

    def support_is_traceable(self, scope, episode):
        candidates, assessments = episode.get("candidate_ids"), episode.get("assessment_ids")
        positive_cells = episode.get("positive_cells")
        if not (candidates or positive_cells) or not assessments:
            return False
        row = self.db.execute(
            """SELECT v.profile_key FROM af_episode_versions v WHERE v.patient=? AND v.stream=?
               AND v.event_id=? AND v.version=?""",
            (*scope, episode["event_id"], episode["event_version"]),
        ).fetchone()
        if row is None:
            return False
        key = row["profile_key"]
        if positive_cells:
            count = self.db.execute(
                """SELECT count(*) FROM json_each(?) refs JOIN af_temporal_cell_versions c
                     ON c.cell_id=json_extract(refs.value,'$.cell_id')
                    AND c.version=json_extract(refs.value,'$.cell_version')
                    AND c.revision_id=json_extract(refs.value,'$.revision_id')
                   WHERE c.patient=? AND c.stream=? AND c.profile_key=? AND c.available_at<=?
                   AND c.decision_watermark<=? AND json_extract(c.body,'$.state')='positive'""",
                (encode(positive_cells), *scope, key, episode["available_at"], episode["decision_watermark"]),
            ).fetchone()[0]
            if count != len(positive_cells):
                return False
        count = self.db.execute(
            """SELECT count(*) FROM (
                 SELECT DISTINCT c.id FROM af_candidates c JOIN windows w ON w.id=c.window_id
                 JOIN json_each(?) ids ON ids.value=c.id
                 WHERE w.patient=? AND w.stream=? AND c.profile_key=?
               )""", (encode(candidates), *scope, key),
        ).fetchone()[0]
        if count != len(set(candidates)):
            return False
        count = self.db.execute(
            """SELECT count(*) FROM (
                 SELECT DISTINCT a.assessment_id FROM af_assessments a JOIN windows w ON w.id=a.window_id
                 JOIN json_each(?) ids ON ids.value=a.assessment_id
                 WHERE w.patient=? AND w.stream=? AND a.profile_key=?
               )""", (encode(assessments), *scope, key),
        ).fetchone()[0]
        return count == len(set(assessments))
