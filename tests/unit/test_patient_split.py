import csv
import json

import pytest

from agent.evaluation.patient_split import main, make_split


def test_grouped_split_is_reproducible_and_frozen(tmp_path, capsys):
    metadata = tmp_path / "metadata.csv"
    metadata.write_text("patient_id,record_id\nalpha,r1\nalpha,r2\nbeta,r3\ngamma,r4\ndelta,r5\n", encoding="utf-8")
    for i in range(1, 6):
        record = tmp_path / f"r{i}"
        record.mkdir()
        (record / f"r{i}_ecg_labels.csv").write_text(
            "start_file_index,start_qrs_index,end_file_index,end_qrs_index\n" + "0,1,0,2\n" * i, encoding="utf-8",
        )
    args = dict(fractions=("0.5", "0.25", "0.25"), seed=27, version="fixture-1")
    rows, summary = make_split(metadata, tmp_path, **args)
    assert (rows, summary) == make_split(metadata, tmp_path, **args)
    assert summary["patient_counts"] == {"train": 2, "validation": 1, "test": 1}
    assert summary["patients_with_multiple_records"] == 1
    first, second = [row for row in rows if row["record_id"] in ("r1", "r2")]
    assert first["patient_id"] == second["patient_id"] and first["split"] == second["split"]
    assert first["patient_reference_events"] == second["patient_reference_events"] == 3
    output = tmp_path / "split_manifest.csv"
    cli = ["--metadata", str(metadata), "--records", str(tmp_path), "--output", str(output),
           "--version", "fixture-1", "--seed", "27", "--fractions", "0.5", "0.25", "0.25"]
    assert main(cli) == 0
    assert json.loads(capsys.readouterr().out)["split_id"] == summary["split_id"]
    with output.open(newline="", encoding="utf-8") as file:
        assert {row["split_id"] for row in csv.DictReader(file)} == {summary["split_id"]}
    with pytest.raises(SystemExit) as err:
        main(cli)
    assert err.value.code == 1
    changed = tmp_path / "r1" / "r1_ecg_labels.csv"
    with changed.open("a", encoding="utf-8") as file:
        file.write("0,3,0,4\n")
    assert make_split(metadata, tmp_path, **args)[1]["split_id"] != summary["split_id"]
