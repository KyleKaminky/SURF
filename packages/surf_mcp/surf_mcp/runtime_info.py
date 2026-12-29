"""Bounded identity and compatibility metadata for the serving process."""

from __future__ import annotations

import hashlib
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from surf_analysis.amc_evidence import AMC_SCHEMA
from surf_analysis.inspection import SCHEMAS as INSPECTION_SCHEMAS
from surf_analysis.observations import OBSERVATION_SCHEMAS
from surf_analysis.sweep import (
    ADAPTIVE_SWEEP_SCHEMAS,
    EPISODE_MODULATION_SCHEMAS,
    FIXED_SWEEP_SCHEMAS,
)
from surf_analysis.wide_inspection import LIVE_ROW_SCHEMA, WIDE_INSPECTION_SCHEMAS

from .broadcast_stream import STREAM_SCHEMA
from .receiver_readiness import PROBE_SCHEMA

SUPPORTED_METADATA_SCHEMAS = tuple(
    sorted(
        {
            PROBE_SCHEMA,
            STREAM_SCHEMA,
            AMC_SCHEMA,
            *OBSERVATION_SCHEMAS,
            *INSPECTION_SCHEMAS,
            *WIDE_INSPECTION_SCHEMAS,
            LIVE_ROW_SCHEMA,
            *FIXED_SWEEP_SCHEMAS,
            *ADAPTIVE_SWEEP_SCHEMAS,
            *EPISODE_MODULATION_SCHEMAS,
        }
    )
)

MAX_BINARY_BYTES = 64 * 1024 * 1024
MAX_SOURCE_BYTES = 256 * 1024
# The combined server, analysis and optional AMC packages now exceed 64 modules.
MAX_SOURCE_FILES = 80


def _file_sha256(path: Path, limit: int) -> str | None:
    try:
        if not path.is_file() or path.stat().st_size > limit:
            return None
        digest = hashlib.sha256()
        total = 0
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            while chunk := stream.read(64 * 1024):
                total += len(chunk)
                if total > limit:
                    return None
                digest.update(chunk)
            after = os.fstat(stream.fileno())
        if before.st_mtime_ns != after.st_mtime_ns or before.st_size != total:
            return None
    except OSError:
        return None
    return digest.hexdigest()


def _source_sha256(paths: tuple[Path, ...]) -> str | None:
    if len(paths) > MAX_SOURCE_FILES:
        return None
    digest = hashlib.sha256()
    for path in paths:
        fingerprint = _file_sha256(path, MAX_SOURCE_BYTES)
        if fingerprint is None:
            return None
        digest.update(bytes.fromhex(fingerprint))
    return digest.hexdigest()


class RuntimeInfo:
    def __init__(self, repository_root: Path, binary: Path, server_source: Path) -> None:
        self.server = {
            "instance_id": uuid.uuid4().hex,
            "pid": os.getpid(),
            "started_at": time.time(),
            "repository_root": str(repository_root),
            "python_executable": sys.executable,
        }
        binary = binary.expanduser().absolute()
        try:
            exists = binary.is_file()
        except OSError:
            exists = False
        self.receiver_binary = {
            "path": str(binary),
            "exists": exists,
            "executable": exists and os.access(binary, os.X_OK),
            "sha256": _file_sha256(binary, MAX_BINARY_BYTES) if exists else None,
        }
        # Include the entry point explicitly for "python -m surf_mcp.server".
        sources = {server_source}
        for name, module in sys.modules.copy().items():
            if name.partition(".")[0] in ("surf_mcp", "surf_analysis"):
                source = getattr(module, "__file__", None)
                if isinstance(source, str) and source.endswith(".py"):
                    sources.add(Path(source))
        self.source_paths = tuple(sorted(sources))
        self.source_sha256 = _source_sha256(self.source_paths)

    def report(self) -> dict[str, Any]:
        current = _source_sha256(self.source_paths) if self.source_sha256 is not None else None
        changed = None if current is None else current != self.source_sha256
        return {
            "schema_version": "surf.runtime_info.v1",
            "server": {
                **self.server,
                "source_sha256": self.source_sha256,
                "source_changed_since_start": changed,
            },
            "receiver_binary": dict(self.receiver_binary),
            "supported_metadata_schemas": list(SUPPORTED_METADATA_SCHEMAS),
            "raw_iq_exposed": False,
        }
