from scripts.prepare_v1_evaluation_data import csv_rows, number


def test_music_metadata_preserves_holter_rhythm_and_distinguishes_blank_pause(tmp_path):
    metadata = tmp_path / "subject-info.csv"
    metadata.write_text(
        "Patient ID;Holter  rhythm ;Longest RR pause (ms)\n"
        "P0001;0;\n"
        "P0002;1;2800,5\n",
        encoding="utf-8",
    )
    sinus, other = csv_rows(metadata, delimiter=";")
    assert number(sinus["Holter rhythm"]) == 0
    assert number(sinus["Longest RR pause (ms)"]) is None
    assert number(other["Holter rhythm"]) == 1
    assert number(other["Longest RR pause (ms)"]) == 2800.5
