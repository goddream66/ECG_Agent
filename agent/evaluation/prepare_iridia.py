"""Materialize model-ready IRIDIA windows without reading reference annotations."""

import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
from functools import partial
from multiprocessing import get_context
from pathlib import Path

from agent.data.adapters import iridia_af as iridia
from agent.data.assets import sha256
from agent.data.iridia_preprocessed import input_contract, prepare_record
from agent.processing.ecgfounder_model import ECGFounderModelManifest
from agent.schema import encode, stable_id


def records_from_metadata(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = [row["record_id"] for row in csv.DictReader(file)]
    if not rows or len(rows) != len(set(rows)) or any(
            not identity or identity in (".", "..") or "/" in identity or "\\" in identity for identity in rows):
        raise ValueError("metadata requires unique safe record IDs")
    return rows


def prepare_one(record_id, *, records, metadata, output, model):
    record = iridia.manifest(records / record_id, metadata, record_id)
    return prepare_record(output, record, model)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("records", "metadata", "model-manifest", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--record", action="append", help="prepare only these record IDs")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        if args.workers < 1:
            raise ValueError("preprocessing worker count must be positive")
        metadata_hash = sha256(args.metadata)
        ids = records_from_metadata(args.metadata)
        if args.record:
            if len(set(args.record)) != len(args.record) or set(args.record) - set(ids):
                raise ValueError("every requested record must be unique and present in metadata")
            ids = args.record
        model = ECGFounderModelManifest.load(args.model_manifest)
        profile = input_contract(model)
        args.output.mkdir(parents=True, exist_ok=True)
        path = args.output / "profile.json"
        contract = encode(profile | {"profile_sha256": stable_id(profile)}) + "\n"
        try:
            with path.open("x", encoding="utf-8", newline="\n") as file:
                file.write(contract)
        except FileExistsError:
            if path.read_text(encoding="utf-8") != contract:
                raise ValueError("existing cache profile differs from this preprocessing contract") from None
        process = partial(prepare_one, records=args.records, metadata=args.metadata, output=args.output, model=model)
        if args.workers == 1:
            for identity in ids:
                print(encode(process(identity)), flush=True)
        else:
            with ProcessPoolExecutor(args.workers, mp_context=get_context("spawn")) as pool:
                for item in pool.map(process, ids):
                    print(encode(item), flush=True)
        if sha256(args.metadata) != metadata_hash:
            raise ValueError("dataset metadata changed during preprocessing")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
