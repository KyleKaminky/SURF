from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_receiver_lease(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SURF_RECEIVER_LOCK_PATH", str(tmp_path / "receiver.lock"))
