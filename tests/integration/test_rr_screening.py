import json

import numpy as np

from agent.cli import main
from agent.evaluation.af_screening_comparison import committed_windows, compare_screening
from agent.processing.observations import RhythmObservation
from agent.proactive import ProactiveEngine
from agent.repositories.af_repository import import_observation
from agent.repositories.sqlite_state_repository import StateStore
from agent.reviews.measurement_revision import MeasurementRevisionService
from agent.schema import MonitoringProfile, SignalWindow, now, shift
from agent.streaming.rr_screening import commit_fusion


def test_paired_screening_keeps_an_unreleased_guard_as_an_abstention(tmp_path):
    scope = "p", "s"
    origin = "2026-01-01T00:00:00+00:00"
    phase = (np.arange(200) / 200 + 0.5) % 1 - 0.5
    raw = np.tile(np.exp(-0.5 * (phase / 0.025) ** 2), 10)
    with StateStore(tmp_path / "paired.sqlite3") as store:
        engine = ProactiveEngine(store, MonitoringProfile(stride_seconds=5))
        for index, start in enumerate((0, 1000)):
            window = SignalWindow(*scope, "r", origin, "replay", start, 200, "I", "mV", "fixture", raw)
            assert engine.ingest(window, source="fixture", cursor=start + 1000)
            with store.transaction(write=True):
                prefix = f"source-{index}"
                import_observation(store, scope, RhythmObservation(
                    prefix + "-rr", window.window_id, "rr", "1", "usable", label="non_AF_or_other",
                ))
                for producer in ("model", "or"):
                    import_observation(store, scope, RhythmObservation(
                        prefix + producer, window.window_id, producer, "1", "usable",
                        label="AF_suspected" if producer == "or" else None,
                        score=5 if producer == "model" else None,
                        score_semantics="af_logit" if producer == "model" else None,
                        required_input_end_sample=window.sample_end + 500,
                    ))
        identities = {"rr": ("rr", "1"), "ecgfounder": ("model", "1"), "fusion": ("or", "1")}
        rows = list(committed_windows(store, scope, "r", shift(origin, 15), now(), identities))
    assert [row["sample_start"] for row in rows] == [0, 1000]
    assert rows[0]["branches"]["ecgfounder"]["observation_id"] == "source-0model"
    assert rows[1]["branches"]["ecgfounder"] is None and rows[1]["branches"]["fusion"] is None
    config = {"score_threshold": 2, "activation_cells": 1, "activation_seconds": 5, "termination_cells": 1,
              "termination_seconds": 5, "known_negative_bridge_seconds": 0}
    result = compare_screening({
        "patient_id": "p", "record_id": "r", "visible_until_sample": 3000, "windows": rows,
        "benchmark_mask": [[0, 15]], "references": [{"id": "ref", "intervals": [[0, 15]]}],
    }, config, 0.5)["conditions"]
    assert result["rr"]["window_metrics"]["fn"] == 2
    assert result["ecgfounder"]["window_metrics"]["tp"] == 1
    assert result["fusion"]["window_metrics"]["af_abstained"] == 1


def test_rr_cli_revision_and_window_tool_are_scoped_and_time_bounded(tmp_path, capsys):
    scope = "p", "s"
    origin = "2026-01-01T00:00:00+00:00"
    fs = 125
    phase = (np.arange(1250) / fs + 0.5) % 1 - 0.5
    raw = np.exp(-0.5 * (phase / 0.025) ** 2)
    window = SignalWindow(*scope, "r", origin, "replay", 0, fs, "I", "mV", "fixture", raw)
    db = tmp_path / "ecg.sqlite"
    with StateStore(db) as store:
        assert ProactiveEngine(store, MonitoringProfile()).ingest(window, source="fixture", cursor=1250)
    source = ["--patient", "p", "--stream", "s", "--window-id", window.window_id]
    cli = ["--db", str(db)]
    query = cli + ["query", "ecg-window-analysis"] + source
    screen = cli + ["rr-screen", "--measurement-source", "effective"] + source

    assert main(query) == 0
    unprocessed = json.loads(capsys.readouterr().out)["result"]
    assert unprocessed["rhythm_status"] == "not_computed"
    assert unprocessed["measurement"]["heart_rate_bpm"] == 60
    assert main(screen) == 0
    frozen = json.loads(capsys.readouterr().out)
    assert frozen["counts"] == {"published": 1, "non_AF_or_other": 1}
    assert main(screen) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["unchanged"] == 1
    cutoff = now()

    with StateStore(db) as store:
        revision = MeasurementRevisionService(store).submit(
            scope, window.window_id, "human-1", unprocessed["measurement"]["observation_id"], actor="test",
            reason="confirmed_peaks", peaks=[125, 250, 375, 500],
        )
        assert revision["added"]
    assert main(screen) == 0
    assert json.loads(capsys.readouterr().out)["counts"] == {"published": 1, "analysis_unavailable": 1}
    assert main(query) == 0
    current = json.loads(capsys.readouterr().out)["result"]
    assert current["measurement"]["heart_rate_bpm"] == 60
    assert current["measurement"]["method"] == "reviewed_r_peaks"
    after, = current["rhythm"]
    assert after["label"] == "analysis_unavailable"
    assert after["reason"] == "insufficient_valid_rr"
    assert after["uses_current_measurement"]

    assert main(query + ["--available-by", cutoff]) == 0
    previous = json.loads(capsys.readouterr().out)["result"]
    before, = previous["rhythm"]
    assert before["label"] == "non_AF_or_other"
    assert after["supersedes"] == before["observation_id"]

    with StateStore(db) as store:
        with store.transaction(write=True):
            model = RhythmObservation("model-id", window.window_id, "model", "1", "usable", score=5.0,
                                      score_semantics="af_logit", required_input_end_sample=1500)
            assert import_observation(store, scope, model)
    assert main(query) == 0
    assert len(json.loads(capsys.readouterr().out)["result"]["rhythm"]) == 1

    with StateStore(db) as store:
        with store.transaction(write=True):
            store.record_release(scope, "r", shift(window.record_start, 12), now())
            source_window = json.loads(store.window(window.window_id)["body"])
            # Use two committed branches to verify that a positive survives the OR and the guard.
            _, merged = commit_fusion(store, scope, source_window, after,
                                     {"observation_id": "model-id", "available_at": now(), "status": "success",
                                      "quality": "usable", "score": 5.0, "score_semantics": "af_logit",
                                      "producer": "model", "producer_version": "1", "required_input_end_sample": 1500},
                                     producer="fusion", version="1", threshold=2.0)
            assert merged.label == "AF_suspected"
    assert main(query) == 0
    combined = json.loads(capsys.readouterr().out)["result"]
    assert len(combined["rhythm"]) == 3

    assert main(query + ["--until", shift(window.record_start, 9)]) == 0
    assert json.loads(capsys.readouterr().out)["result"] is None
    assert main(query + ["--patient", "other"]) == 0
    assert json.loads(capsys.readouterr().out)["result"] is None
