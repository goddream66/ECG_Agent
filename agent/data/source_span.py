"""A half-open interval mapped from stream samples to one local source asset."""

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class SourceSpan:
    source_asset_id: str
    source_file_index: int | None
    source_file_name: str
    source_file_sample_start: int
    source_file_sample_end: int
    stream_sample_start: int
    stream_sample_end: int
    hdf5_key: str | None
    source_sha256: str
    schema_version: str = "1.0"

    def __post_init__(self):
        asset_length = self.source_file_sample_end - self.source_file_sample_start
        stream_length = self.stream_sample_end - self.stream_sample_start
        if min(self.source_file_sample_start, self.stream_sample_start) < 0 or not asset_length == stream_length > 0:
            raise ValueError("source span requires matching positive sample intervals")

    def to_dict(self):
        return asdict(self)
