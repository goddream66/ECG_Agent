"""Local single-segment WFDB adapter."""

from pathlib import Path

import wfdb

from agent.data.assets import SourceAsset, sha256
from agent.schema import SignalWindow, stable_id


def normalize_record_path(path):
    path = Path(path).resolve()
    return path.with_suffix("") if path.suffix.lower() == ".hea" else path


def read_header(path):
    header = wfdb.rdheader(str(path))
    if not isinstance(header, wfdb.Record) or not header.sig_name:
        raise ValueError("expected a single-segment WFDB record with at least one lead")
    return header


def wfdb_manifest(path):
    path = normalize_record_path(path)
    header = read_header(path)
    files = [Path(f"{path}.hea")]
    for name in sorted(set(header.file_name)):
        relative = Path(name)
        candidate = (path.parent / relative).resolve()
        if relative.is_absolute() or not candidate.is_relative_to(path.parent):
            raise ValueError("WFDB signal files must be local to the recording directory")
        files.append(candidate)
    assets = [{"name": asset.relative_to(path.parent).as_posix(), "sha256": sha256(asset)} for asset in files]
    body = {"source_format": "wfdb_single_segment", "assets": assets,
            "samples": int(header.sig_len), "sampling_rate_hz": float(header.fs)}
    return stable_id(body), body


def wfdb_source_assets(path, manifest, record_id):
    return tuple(
        SourceAsset.local(
            path.parent / item["name"], dataset_id="wfdb_local", dataset_version="unversioned",
            record_id=record_id, relative_path=item["name"],
            file_format="wfdb_header" if item["name"] == f"{path.name}.hea" else "wfdb_signal",
            checksum=item["sha256"],
        )
        for item in manifest["assets"]
    )


def replay_wfdb(path, *, patient, stream, record, start, time_basis, lead, seconds, stride=None, resume_sample=0, assets=()):
    path = normalize_record_path(path)
    header = read_header(path)
    index = header.sig_name.index(lead) if lead is not None else 0
    asset_ids = tuple(asset.source_asset_id for asset in assets if asset.source_relative_path in {
        f"{path.name}.hea", Path(header.file_name[index]).as_posix(),
    })
    fs = float(header.fs)
    if not 80 <= fs <= 4000:
        raise ValueError("WFDB sampling rate must be between 80 and 4000 Hz")
    width = round(seconds * fs)
    step = width if stride is None else round(stride * fs)
    if resume_sample > header.sig_len or resume_sample % step:
        raise ValueError("WFDB checkpoint does not match the recording or window size")
    stop = max(0, header.sig_len - width + 1)
    block_size = max(1, 300 // seconds) * step
    for block_start in range(resume_sample, stop, block_size):
        offsets = range(0, min(block_size, stop - block_start), step)
        block_end = block_start + offsets[-1] + width
        block = wfdb.rdrecord(str(path), sampfrom=block_start, sampto=block_end, channels=[index])
        for offset in offsets:
            yield SignalWindow(
                patient, stream, record, start, time_basis, block_start + offset,
                fs, header.sig_name[index], header.units[index], f"{path}.hea",
                block.p_signal[offset:offset + width, 0], source_asset_ids=asset_ids,
            )
