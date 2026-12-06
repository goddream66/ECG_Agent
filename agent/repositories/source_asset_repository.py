"""Register immutable waveform file identity separately from local storage paths."""

import json

from agent.schema import encode, now


DDL = """
CREATE TABLE source_assets (
    source_asset_id TEXT PRIMARY KEY,
    body TEXT NOT NULL
);
CREATE TABLE replay_source_assets (
    patient TEXT NOT NULL, stream TEXT NOT NULL, record TEXT NOT NULL, source_asset_id TEXT NOT NULL,
    storage_uri TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(patient,stream,record,source_asset_id),
    FOREIGN KEY(patient,stream,record) REFERENCES replay_manifests(patient,stream,record) ON DELETE CASCADE,
    FOREIGN KEY(source_asset_id) REFERENCES source_assets(source_asset_id)
);
"""


class SourceAssetRepository:
    def __init__(self, store):
        self.db = store.db

    def register(self, scope, record_id, assets):
        # The caller binds the source manifest in the same transaction.
        if not self.db.in_transaction:
            raise RuntimeError("asset registration requires the manifest transaction")
        created = now()
        for asset in assets:
            if asset.source_record_id != record_id:
                raise ValueError("source asset belongs to a different record")
            value = asset.to_dict()
            location = value.pop("storage_uri")
            body = encode(value)
            identity = asset.source_asset_id
            self.db.execute("INSERT OR IGNORE INTO source_assets VALUES (?,?)", (identity, body))
            existing = self.db.execute("SELECT body FROM source_assets WHERE source_asset_id=?", (identity,)).fetchone()
            if existing["body"] != body:
                raise ValueError("source asset identity has conflicting immutable metadata")
            self.db.execute("INSERT OR IGNORE INTO replay_source_assets VALUES (?,?,?,?,?,?)",
                            (*scope, record_id, identity, location, created))
            row = self.db.execute(
                """SELECT storage_uri FROM replay_source_assets
                   WHERE patient=? AND stream=? AND record=? AND source_asset_id=?""",
                (*scope, record_id, identity),
            ).fetchone()
            if row["storage_uri"] != location:
                raise ValueError("source asset storage location changed within a replay context")

    def for_record(self, scope, record_id):
        rows = self.db.execute(
            """SELECT a.body,r.storage_uri,r.created_at FROM replay_source_assets r
               JOIN source_assets a USING(source_asset_id)
               WHERE r.patient=? AND r.stream=? AND r.record=? ORDER BY r.source_asset_id""", (*scope, record_id),
        )
        return [json.loads(row["body"]) | {"storage_uri": row["storage_uri"], "created_at": row["created_at"]}
                for row in rows]
