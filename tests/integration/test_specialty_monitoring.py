import json

import numpy as np
import pytest
import wfdb

from agent.cli import main
from agent.core.proposal_workflow import run_pending_proposals
from agent.proactive import ProactiveEngine
from agent.processing.specialty_beats import check_pause
from agent.repositories.alert_repository import AlertRepository
from agent.repositories.event_repository import EventRepository
from agent.repositories.sqlite_state_repository import StateStore
from agent.schema import MonitoringProfile, SignalWindow, now, shift, timestamp


FS = 125
START = timestamp("2026-01-01T00:00:00Z")
SCOPE = ("patient", "ecg")
SCOPE_ARGS = ["--patient", SCOPE[0], "--stream", SCOPE[1]]


def signal_with_beats(length, regular, ventricular=()):
    time = np.arange(round(length * FS)) / FS
    signal = 0.006 * np.sin(2 * np.pi * time / 3)
    for center in regular:
        signal += np.exp(-0.5 * ((time - center) / 0.021) ** 2)
    for center in ventricular:
        signal -= np.exp(-0.5 * ((time - center) / 0.040) ** 2)
    return signal


def window(signal, start):
    return SignalWindow(*SCOPE, "sample", START, "replay", start * FS, FS, "II", "mV", "fixture",
                        signal[start * FS:(start + 10) * FS])


@pytest.mark.parametrize(("sustained_seconds", "kind", "reference_count"), (
    (30, "nsvt_suspected", 4),
    (0.8, "vt_suspected", 3),
))
def test_native_beats_cross_window_resume_pause_and_internal_alert(tmp_path, capsys, sustained_seconds,
                                                                 kind, reference_count):
    path = tmp_path / "state.sqlite3"
    waveform = signal_with_beats(30, [*range(1, 9), 11, *range(15, 30)], [8.6, 9.1, 9.6])
    profile = MonitoringProfile(stride_seconds=5, specialty={
        "pvc_screening": True, "pause_seconds": 3, "alerts": True,
        "ventricular_run_min_bpm": 100, "sustained_seconds": sustained_seconds,
    })
    with StateStore(path) as store:
        assert ProactiveEngine(store, profile).ingest(window(waveform, 0), source="fixture", cursor=1)
    with StateStore(path) as store:
        engine = ProactiveEngine(store, profile)
        for start in (5, 10, 15, 20):
            assert engine.ingest(window(waveform, start), source="fixture", cursor=start + 1)
        assert not engine.ingest(window(waveform, 20), source="fixture", cursor=21)
        repo = EventRepository(store)
        events = {event.event_type: event for event in repo.recent(SCOPE, shift(START, 30), now())}
        assert events["long_rr_suspected"].payload["rr_seconds"] == pytest.approx(4, abs=0.02)
        assert events["ventricular_couplet_suspected"].payload["beat_count"] == 2
        run = events[kind]
        assert run.payload["beat_count"] == 3 and len(run.evidence_refs) == reference_count
        assert repo.history(("other", SCOPE[1]), run.event_id, shift(START, 30), now())["versions"] == []
        alerts = AlertRepository(store).recent(SCOPE, shift(START, 30), now())
        assert {alert.alert_type for alert in alerts} == set(events)
        assert all(alert.delivery_mode == "internal_only" for alert in alerts)
        reviews = run_pending_proposals(store, SCOPE)["tasks"]
        assert len(reviews) == 3 and all(review["status"] == "evidence_available" for review in reviews)
        assert run_pending_proposals(store, SCOPE)["processed"] == 0
    args = ["--db", str(path)]
    assert main([*args, "specialty-alerts", *SCOPE_ARGS]) == 0
    assert json.loads(capsys.readouterr().out)["inputs_processed"] == 0
    assert main([*args, "specialty-summary", *SCOPE_ARGS, "--record", "sample", "--until", shift(START, 30)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["pvc_count"] == 3
    assert summary["suspected_long_rr_count"] == 1
    assert summary["usable_waveform_seconds"] == pytest.approx(30 - 0.48)
    assert main([*args, "stream-progress", *SCOPE_ARGS, "--record", "sample"]) == 0
    assert json.loads(capsys.readouterr().out)["record_progress"]["specialty_through_sample"] == 30 * FS - 30


def test_pause_rejects_disagreement_and_does_not_bridge_missing_windows(tmp_path, monkeypatch):
    import agent.processing.specialty_beats as beats

    monkeypatch.setattr(beats, "xqrs_detect", lambda *args, **kwargs: np.array([125, 250, 625]))
    outcome = check_pause(np.zeros(800), FS, 0, 125, 625)
    assert outcome == ("unassessable", "peak_detectors_disagree")

    waveform = signal_with_beats(30, range(1, 30))
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = ProactiveEngine(store, MonitoringProfile(specialty={"pause_seconds": 3}))
        for start in (0, 20):
            assert engine.ingest(window(waveform, start), source="fixture", cursor=start + 1)
        events = EventRepository(store).recent(SCOPE, shift(START, 30), now())
        assert {episode.event_type for episode in events} == {"stream_gap"}
        assert store.db.execute("SELECT count(*) FROM specialty_observations WHERE kind='pause'").fetchone()[0] == 0


def test_specialty_waits_for_release_and_is_independent_of_chunk_size(tmp_path, capsys):
    waveform = signal_with_beats(20, [*range(1, 9), *range(11, 20)], [8.6, 9.1, 9.6])
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"specialty": {"pvc_screening": True}}), encoding="utf-8")
    timelines = []
    for i, boundaries in enumerate(((0, 2500), (0, 1201, 1730, 2500))):
        db, journal = tmp_path / f"state{i}.db", tmp_path / f"wave{i}.jsonl"
        settings = ["--db", str(db)]
        command = [*settings, "monitor-chunks", *SCOPE_ARGS, "--record", "sample", "--start", START,
                   "--lead-name", "II", "--lead", "II", "--fs", str(FS), "--unit", "mV",
                   "--profile", str(profile), str(journal)]
        with journal.open("w", encoding="utf-8") as file:
            for left, right in zip(boundaries, boundaries[1:]):
                print(json.dumps({"type": "chunk", "stream_sample_start": left, "source_sample_start": left,
                                  "source_asset_id": "synthetic", "source_file_name": "synthetic.bin",
                                  "samples": waveform[left:right, None].tolist()}), file=file)
        assert main(command) == 0
        assert json.loads(capsys.readouterr().out)["committed_windows"] == 0
        with journal.open("a", encoding="utf-8") as file:
            print(json.dumps({"type": "release", "sample_end": len(waveform)}), file=file)
        assert main(command) == 0
        assert json.loads(capsys.readouterr().out)["committed_windows"] == 3
        assert main([*settings, "specialty-observations", *SCOPE_ARGS, "--record", "sample", "--kind",
                     "beat", "--until", shift(START, 20)]) == 0
        rows = json.loads(capsys.readouterr().out)
        timelines.append([(row["start_sample"], row["label"]) for row in rows])
    assert timelines[0] == timelines[1]
    assert sum(label == "PVC_suspected" for _, label in timelines[0]) == 3


def test_wfdb_and_json_replay_provenance_with_beat_scoring(tmp_path, capsys):
    waveform = signal_with_beats(20, range(1, 20))
    wfdb.wrsamp("sample", fs=FS, units=["mV"], sig_name=["II"], p_signal=waveform[:, None], write_dir=str(tmp_path))
    wfdb.wrann("sample", "atr", np.array([125, 250, 375, 499, 500]), symbol=["N", "V", "F", "+", "N"],
               aux_note=["", "", "", "(VF", ""], write_dir=str(tmp_path))
    args = ["--db", str(tmp_path / "state.sqlite3")]
    record = [*SCOPE_ARGS, "--record", "sample"]
    base = str(tmp_path / "sample")
    assert main([*args, "replay", *record, "--start", START, base]) == 0
    capsys.readouterr()
    reference = [*args, "specialty-import", *record, "--producer", "review-v1", "--annotation", "atr", base]
    assert main(reference) == 0
    assert json.loads(capsys.readouterr().out)["observations_written"] == 5
    assert main(reference) == 0
    assert json.loads(capsys.readouterr().out)["observations_written"] == 0
    with StateStore(tmp_path / "state.sqlite3") as store:
        assert not EventRepository(store).recent(SCOPE, shift(START, 20), now())
    assert main([*reference, "--alerts"]) == 0
    assert json.loads(capsys.readouterr().out)["events_written"] == 1
    assert main([*reference, "--alerts"]) == 0
    assert json.loads(capsys.readouterr().out)["events_written"] == 0
    detector = tmp_path / "external.jsonl"
    rows = [{"sample": sample, "label": label} for sample, label in (
        (125, "PVC_suspected"), (251, "PVC_suspected"), (375, "PVC_suspected"), (500, "non_pvc"),
    )]
    detector.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    assert main([*args, "specialty-import", *record, "--producer", "external-v1",
                 "--source-kind", "detector", str(detector)]) == 0
    capsys.readouterr()
    assert main([*args, "specialty-score", *record, "--detector", "external-v1", "--reference",
                 "review-v1", "--since", START, "--until", shift(START, 20), "--tolerance-ms", "50"]) == 0
    score = json.loads(capsys.readouterr().out)
    assert (score["tp"], score["fp"], score["fn"], score["reference_unassessable_beats"]) == (1, 1, 0, 1)
    assert score["f1"] == pytest.approx(2 / 3)
    with StateStore(tmp_path / "state.sqlite3") as store:
        event, = EventRepository(store).recent(SCOPE, shift(START, 20), now())
        assert event.event_type == "vf_onset" and event.provenance["source_kind"] == "reference"
        assert event.event_time_end is None and event.boundary_semantics == "annotation_onset"
        alert, = AlertRepository(store).recent(SCOPE, shift(START, 20), now())
        assert alert.evidence_refs == [{"event_id": event.event_id, "event_version": 1}]


def test_heart_rate_recovery_uses_registered_endpoint_and_visible_windows(tmp_path, capsys):
    path = tmp_path / "state.sqlite3"
    waveform = signal_with_beats(30, [*np.arange(0.5, 10, 0.5), *np.arange(10.5, 30, 1)])
    with StateStore(path) as store:
        engine = ProactiveEngine(store, MonitoringProfile())
        for start in (0, 10, 20):
            engine.ingest(window(waveform, start), source="fixture", cursor=start + 1)
    context = {
        "patient": SCOPE[0], "stream": SCOPE[1], "session_id": "s1", "version": "1",
        "time_domain_id": "replay", "scenario": "exercise_testing",
        "phases": [
            {"id": "exercise", "source": "ergometer", "version": "1", "phase": "exercise",
             "start": START, "end": shift(START, 10), "available_at": shift(START, 10), "end_status": "observed"},
            {"id": "recovery", "source": "ergometer", "version": "1", "phase": "recovery",
             "start": shift(START, 10), "end": shift(START, 30), "available_at": shift(START, 10),
             "recovery_mode": "passive"},
        ],
    }
    ctx = tmp_path / "session.json"
    ctx.write_text(json.dumps(context), encoding="utf-8")
    args = ["--db", str(path)]
    assert main([*args, "rehab-context-add", *SCOPE_ARGS, "--context", str(ctx)]) == 0
    capsys.readouterr()
    command = [*args, "rehab-heart-rate-recovery", *SCOPE_ARGS, "--session-id", "s1", "--recovery-seconds", "20"]
    assert main([*command, "--until", shift(START, 29)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "awaiting_recovery_window"
    assert main([*command, "--until", shift(START, 30)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "available"
    assert result["hrr_bpm"] == pytest.approx(60, abs=2)
    assert len(result["recovery_measurement"]["source_window_ids"]) == 1
    assert main([*command, "--until", shift(START, 30), "--available-by", START]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "session_unavailable"
