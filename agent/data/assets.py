"""Content digests for local waveform assets."""

from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path, PurePosixPath
import re

from agent.schema import stable_id


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

@dataclass(frozen=True)
class SourceAsset:
    dataset_id: str
    dataset_version: str
    source_record_id: str
    source_relative_path: str
    file_format: str
    file_size_bytes: int
    checksum: str
    storage_uri: str
    schema_version: str = "1.0"

    def __post_init__(self):
        relative = PurePosixPath(self.source_relative_path)
        if (not self.dataset_id or not self.dataset_version or not self.source_record_id or not self.file_format
                or not relative.name or relative.is_absolute() or ".." in relative.parts
                or not self.storage_uri.startswith("file:") or type(self.file_size_bytes) is not int
                or self.file_size_bytes < 0 or not re.fullmatch(r"[0-9a-f]{64}", self.checksum)):
            raise ValueError("invalid local waveform source asset")

    @property
    def source_asset_id(self):
        return source_asset_id(self.dataset_id, self.dataset_version, self.source_record_id,
                               PurePosixPath(self.source_relative_path).name, self.checksum,
                               relative_path=self.source_relative_path)

    @classmethod
    def local(cls, path, *, dataset_id, dataset_version, record_id, relative_path, file_format, checksum, size=None):
        path = Path(path).resolve(strict=True)
        return cls(dataset_id, dataset_version, record_id, relative_path, file_format,
                   path.stat().st_size if size is None else size, checksum, path.as_uri())

    def to_dict(self):
        return asdict(self) | {
            "source_asset_id": self.source_asset_id,
            "source_file_name": PurePosixPath(self.source_relative_path).name,
        }


def source_asset_id(dataset_id, version, record_id, name, checksum, *, relative_path=None):
    # Preserve SourceSpan references assigned by the first IRIDIA adapter.
    if dataset_id == "iridia_af":
        return stable_id(dataset_id, version, record_id, name, checksum)
    return stable_id(dataset_id, version, record_id, relative_path or name, checksum)
