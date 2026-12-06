"""Persist coalesced AF work and generation-checked downstream handoffs."""

from dataclasses import asdict

from agent.repositories.af_repository import AFRepository
from agent.schema import encode, now


class AFWorkerRepository:
    def __init__(self, store):
        self.store = store
        self.db = store.db

    def subscribe(self, scope, profile, rules):
        AFRepository(self.store).bind_profile(scope, profile)
        rule_profile = asdict(rules)
        for rule in rule_profile["rules"]:
            for key in ("delivery_mode", "alert_priority", "target_alert_rule_id"):
                if rule[key] is None:
                    del rule[key]
        analysis, rule_config = encode(asdict(profile)), encode(rule_profile)
        key = (*scope, profile.key)
        installed = self.db.execute(
            "INSERT OR IGNORE INTO af_worker_subscriptions VALUES (?,?,?,?,?)", (*key, analysis, rule_config),
        ).rowcount
        row = self.db.execute(
            "SELECT rule_profile FROM af_worker_subscriptions WHERE patient=? AND stream=? AND profile_key=?", key,
        ).fetchone()
        if row["rule_profile"] != rule_config:
            raise ValueError("the subscribed AF profile already uses a different rule set")
        latest = self.store.latest(scope) if installed else None
        if latest:
            self.db.execute(
                """INSERT INTO af_runtime_inputs(patient,stream,kind,source_ref,event_start,event_end,available_at)
                   VALUES (?,?, 'subscription',?,?,?,?)""",
                (*scope, profile.key, latest["start"], latest["end"], now()),
            )
        return bool(installed)

    def next_job(self, scope):
        return self.db.execute(
            """SELECT j.*,s.analysis_profile,s.rule_profile FROM af_worker_jobs j
               JOIN af_worker_subscriptions s USING(patient,stream,profile_key)
               WHERE j.patient=? AND j.stream=? AND phase!='idle'
               ORDER BY CASE phase WHEN 'downstream' THEN 0 ELSE 1 END, requested_seq,profile_key LIMIT 1""", scope,
        ).fetchone()

    def jobs(self, scope):
        return [dict(row) for row in self.db.execute(
            """SELECT j.*,p.profile_id,p.version,p.watermark,p.complete,
                 (SELECT min(event_start) FROM af_runtime_inputs i WHERE i.patient=j.patient AND i.stream=j.stream
                    AND i.seq>j.processed_seq AND i.seq<=j.requested_seq) AS pending_event_start,
                 (SELECT max(event_end) FROM af_runtime_inputs i WHERE i.patient=j.patient AND i.stream=j.stream
                    AND i.seq>j.processed_seq AND i.seq<=j.requested_seq) AS pending_event_end
               FROM af_worker_jobs j JOIN af_profiles p USING(patient,stream,profile_key)
               WHERE j.patient=? AND j.stream=? ORDER BY p.profile_id,p.version""", scope,
        )]

    def begin_downstream(self, job, *, reached_head):
        newest = job["requested_seq"] if reached_head else job["processed_seq"]
        self.db.execute(
            """UPDATE af_worker_jobs SET phase='downstream',generation=generation+1,processed_seq=?,
                      failed_attempts=0,last_error=NULL
               WHERE patient=? AND stream=? AND profile_key=? AND generation=? AND phase='aggregate'""",
            (newest, *identity(job)),
        )

    def finish_downstream(self, job):
        return bool(self.db.execute(
            """UPDATE af_worker_jobs SET phase=CASE WHEN requested_seq>processed_seq THEN 'aggregate' ELSE 'idle' END,
                      failed_attempts=0,last_error=NULL
               WHERE patient=? AND stream=? AND profile_key=? AND generation=? AND phase='downstream'""",
            identity(job),
        ).rowcount)

    def record_failure(self, job, error):
        self.db.execute(
            """UPDATE af_worker_jobs SET failed_attempts=failed_attempts+1,last_error=?
               WHERE patient=? AND stream=? AND profile_key=? AND generation=? AND phase=?""",
            (str(error), *identity(job), job["phase"]),
        )


def identity(job):
    return job["patient"], job["stream"], job["profile_key"], job["generation"]
