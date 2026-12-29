"""Explicit downloads only. Pin byte length, revision and digest before deserialization."""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.request import urlopen


@dataclass(frozen=True)
class Artifact:
    url: str
    size: int
    sha256: str

    @property
    def path(self) -> Path:
        root = Path(os.getenv("SURF_AMC_CACHE", "~/.cache/surf/amc")).expanduser()
        return root / self.sha256

    def check(self, data: bytes) -> bytes:
        if len(data) != self.size or hashlib.sha256(data).hexdigest() != self.sha256:
            raise ValueError("AMC checkpoint integrity check failed")
        return data

    def read(self) -> bytes:
        with self.path.open("rb") as source:
            return self.check(source.read(self.size + 1))

    def download(self) -> None:
        try:
            self.read()
            return
        except (FileNotFoundError, ValueError):
            pass
        with urlopen(self.url, timeout=60) as response:
            data = self.check(response.read(self.size + 1))
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            try:
                tmp.write(data)
                tmp.close()
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
