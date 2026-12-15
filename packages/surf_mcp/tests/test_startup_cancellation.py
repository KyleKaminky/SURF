"""Exercise cancellation before a receiver installs its SIGINT handler."""

import os
import select
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from surf_analysis.observation_store import ObservationRepository
from surf_mcp.collector import collect
from surf_mcp.receiver_lease import receiver_lease
from test_observation_collector import settings


@pytest.mark.parametrize(
    ("requested", "stdout", "stderr", "interrupt_exit", "status"),
    [
        pytest.param(True, b"", b"", None, "cancelled", id="requested-before-output"),
        pytest.param(False, b"", b"", None, "failed", id="unrequested-sigint"),
        pytest.param(True, b"", b"", 7, "failed", id="non-signal-exit"),
        pytest.param(True, b"", b"", 0, "failed", id="missing-summary"),
        pytest.param(True, b'{"partial":', b"", None, "failed", id="partial-output"),
        pytest.param(True, b"bad-json\n", b"", None, "failed", id="malformed-output"),
        pytest.param(True, b"", b"private diagnostics\n", None, "failed", id="diagnostics"),
    ],
)
def test_startup_stop_classification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requested: bool,
    stdout: bytes,
    stderr: bytes,
    interrupt_exit: int | None,
    status: str,
) -> None:
    stop = threading.Event()
    ready_read, ready_write = os.pipe()
    binary = tmp_path / "receiver"
    repository = ObservationRepository(tmp_path / "observations.db")
    popen = subprocess.Popen
    children: list[subprocess.Popen[bytes]] = []
    try:
        handler = (
            "signal.SIG_DFL" if interrupt_exit is None else f"lambda *_: sys.exit({interrupt_exit})"
        )
        binary.write_text(
            "\n".join(
                [
                    f"#!{sys.executable}",
                    "import os, signal, sys",
                    f"signal.signal(signal.SIGINT, {handler})",
                    f"os.write(1, {stdout!r})",
                    f"os.write(2, {stderr!r})",
                    f"os.write({ready_write}, b'R')",
                    "signal.pause()" if requested else "os.kill(os.getpid(), signal.SIGINT)",
                    "",
                ]
            )
        )
        binary.chmod(0o700)

        def spawn(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
            kwargs["pass_fds"] = (*kwargs["pass_fds"], ready_write)
            child = popen(*args, **kwargs)
            children.append(child)
            # Make the stop visible only once the child has set its disposition.
            readable, _, _ = select.select([ready_read], [], [], 5)
            assert readable and os.read(ready_read, 1) == b"R"
            if requested:
                stop.set()
            return child

        monkeypatch.setattr(subprocess, "Popen", spawn)
        result = collect(repository, binary, "simulated", settings(), 2, stop)
    finally:
        os.close(ready_read)
        os.close(ready_write)
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=2)

    assert result["status"] == status
    assert result["summary"] is None
    assert result["sample_flow_verified"] is False
    assert result["monitoring"] is False
    assert "private diagnostics" not in (result["error"] or "")
    assert len(children) == 1 and children[0].returncode is not None
    if status == "cancelled":
        assert children[0].returncode == -signal.SIGINT
        assert result["error"] is None
    with receiver_lease():
        pass
