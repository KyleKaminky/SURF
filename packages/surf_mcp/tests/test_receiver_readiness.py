"""Exercise readiness against subprocess doubles and the native ABI fixture over MCP."""

import asyncio
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest
from surf_analysis.observation_store import ObservationRepository
from surf_mcp import receiver_readiness
from surf_mcp.controller import ReceiverController
from surf_mcp.receiver_lease import receiver_lease
from test_runtime_acceptance import DEFAULT_BINARY, REPO_ROOT, surf_client, tool

READY = '{"schema_version":"surf.receiver_probe.v1","status":"ready","board_id":2}'
SIMULATED = '{"schema_version":"surf.receiver_probe.v1","status":"simulated","board_id":null}'


def executable(path: Path, code: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{code}\n")
    path.chmod(0o700)
    return path


def test_missing_binary_and_closed_controller(tmp_path: Path) -> None:
    binary = tmp_path / "missing"
    repository = ObservationRepository(tmp_path / "observations.sqlite3")
    controller = ReceiverController(repository, binary)
    result = controller.check_receiver()
    assert result["status"] == "missing_binary"
    assert result["receiver"] is None
    assert result["receive_tasks"] == []
    assert "build --release" in result["next_step"]

    marker = tmp_path / "called"
    executable(binary, f"from pathlib import Path\nPath({str(marker)!r}).touch()")
    controller.close()
    with pytest.raises(RuntimeError, match="controller is closed"):
        controller.check_receiver()
    assert not marker.exists()


@pytest.mark.parametrize(
    ("statement", "reason"),
    [
        ("time.sleep(30)", "probe_timeout"),
        (f"print({READY!r}, flush=True)\nos.close(1)\ntime.sleep(30)", "probe_timeout"),
        ("os.write(1, b'private_stdout' * 1000)\ntime.sleep(30)", "invalid_probe_output"),
        ("print('private_stdout')", "invalid_probe_output"),
        (f"print({READY!r})\nsys.exit(1)", "probe_execution_failed"),
    ],
)
def test_probe_failure_is_bounded_and_reaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, statement: str, reason: str
) -> None:
    monkeypatch.setattr(receiver_readiness, "PROBE_TIMEOUT_SECONDS", 1.0)
    pid_file = tmp_path / "pid"
    binary = executable(
        tmp_path / "probe",
        "\n".join(
            [
                "import os, signal, sys, time",
                "from pathlib import Path",
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)",
                f"Path({str(pid_file)!r}).write_text(str(os.getpid()))",
                "os.write(2, b'private_stderr' * 10000)",
                statement,
            ]
        ),
    )
    started = time.monotonic()
    report = receiver_readiness.check_receiver(binary, "hackrf-native")
    assert time.monotonic() - started < 4
    assert report["status"] == "check_failed"
    assert report["reason"] == reason
    assert report["receiver"] is None
    assert report["receive_tasks"] == []
    assert "private_" not in json.dumps(report)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)

    executable(binary, f"print({READY!r})")
    assert receiver_readiness.check_receiver(binary, "hackrf-native")["status"] == "ready"


def test_lease_stays_busy_if_probe_is_slow_to_die(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(receiver_readiness, "PROBE_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(receiver_readiness, "PROBE_CLEANUP_TIMEOUT_SECONDS", 0.1)
    pid_file = tmp_path / "pid"
    stubborn = executable(
        tmp_path / "stubborn",
        "\n".join(
            [
                "import os, time",
                "from pathlib import Path",
                f"Path({str(pid_file)!r}).write_text(str(os.getpid()))",
                "time.sleep(10)",
            ]
        ),
    )
    good = executable(tmp_path / "good", f"print({READY!r})")
    with monkeypatch.context() as fault:
        # Simulate the child remaining alive after the supervisor attempts SIGKILL.
        fault.setattr(subprocess.Popen, "kill", lambda _: None)
        started = time.monotonic()
        report = receiver_readiness.check_receiver(stubborn, "hackrf-native")
    pid = int(pid_file.read_text())
    try:
        assert time.monotonic() - started < 4
        assert report["status"] == "check_failed"
        assert report["reason"] == "probe_cleanup_failed"
        assert receiver_readiness.check_receiver(good, "hackrf-native")["status"] == "busy"
    finally:
        os.kill(pid, signal.SIGKILL)

    for _ in range(100):
        report = receiver_readiness.check_receiver(good, "hackrf-native")
        if report["status"] != "busy":
            break
        time.sleep(0.01)
    assert report["status"] == "ready"


@pytest.mark.parametrize(
    ("source", "wire"),
    [
        ("hackrf-native", SIMULATED),
        ("simulated", READY),
        ("hackrf-native", READY + READY),
        ("hackrf-native", READY.replace(".v1", ".v999")),
        ("hackrf-native", READY.replace('"board_id":2', '"board_id":true')),
        ("hackrf-native", READY.replace('"board_id":2', '"board_id":255')),
        ("hackrf-native", READY.replace('"status":"ready"', '"status":"ready","status":"ready"')),
        ("hackrf-native", READY.replace('"board_id":2', '"board_id":2,"raw_iq":[]')),
    ],
)
def test_probe_payload_must_match_source_and_schema(
    source: receiver_readiness.ReceiverSource, wire: str
) -> None:
    assert receiver_readiness._validate_probe(bytearray(wire.encode()), source) == (
        "invalid_probe_output",
        None,
    )


def test_readiness_over_mcp_stdio_with_mock_native_library(tmp_path: Path) -> None:
    binary = Path(os.environ.get("SURF_RF_TEST_BINARY", DEFAULT_BINARY)).resolve()
    assert binary.is_file() and os.access(binary, os.X_OK), "Build surf-rf before running this test"
    macos = sys.platform == "darwin"
    library = tmp_path / ("libhackrf.dylib" if macos else "libhackrf.so")
    subprocess.run(
        [
            "cc",
            "-dynamiclib" if macos else "-shared",
            "-fPIC",
            "-std=gnu11",
            "-pthread",
            str(REPO_ROOT / "crates/surf-rf/tests/fixtures/hackrf_mock.c"),
            "-o",
            str(library),
        ],
        check=True,
    )

    mode_file = tmp_path / "mode"
    lifecycle = tmp_path / "lifecycle"
    launched = tmp_path / "launched"
    missing_library = tmp_path / "missing-library"
    wrapper = executable(
        tmp_path / "receiver",
        "\n".join(
            [
                "import os, sys",
                "from pathlib import Path",
                "assert sys.argv[1:] in [",
                "    ['--source', 'hackrf-native', '--output', 'receiver-check'],",
                "    ['--source', 'simulated', '--output', 'receiver-check'],",
                "]",
                f"Path({str(launched)!r}).touch()",
                f"mode = Path({str(mode_file)!r}).read_text()",
                "os.environ['SURF_TEST_PROBE_MODE'] = mode",
                f"os.environ['SURF_TEST_LIFECYCLE'] = {str(lifecycle)!r}",
                f"library = {str(library)!r}",
                "if mode == 'missing-library':",
                f"    library = {str(missing_library)!r}",
                f"binary = {str(binary)!r}",
                "os.execv(binary, [binary, *sys.argv[1:], '--hackrf-library', library])",
            ]
        ),
    )
    mode_file.write_text("ready")
    state = tmp_path / "mcp"

    async def exercise() -> None:
        async with asyncio.timeout(30), surf_client(wrapper, state) as client:
            tools = {entry.name: entry for entry in (await client.list_tools()).tools}
            assert {"check_receiver", "get_runtime_info", "get_receiver_status"} <= tools.keys()
            assert set(tools["check_receiver"].inputSchema["properties"]) == {"source"}
            runtime = await tool(client, "get_runtime_info")
            assert receiver_readiness.PROBE_SCHEMA in runtime["supported_metadata_schemas"]
            invalid = await client.call_tool("check_receiver", {"source": "/tmp/not-a-source"})
            assert invalid.isError
            assert not launched.exists()
            with receiver_lease():
                for source in ("hackrf-native", "simulated"):
                    busy = await tool(client, "check_receiver", source=source)
                    assert busy["status"] == "busy"
                    assert busy["source"] == source
                    assert busy["receive_tasks"] == []
                    assert busy["reason"] == "busy"
                    assert not launched.exists()
                    assert not lifecycle.exists()

            simulation = await tool(client, "check_receiver", source="simulated")
            assert simulation["status"] == simulation["source"] == "simulated"
            assert simulation["receiver"] is None
            assert simulation["sample_flow_verified"] is False
            assert simulation["receive_tasks"]
            assert not lifecycle.exists()

            native = await tool(client, "check_receiver")
            assert native["schema_version"] == "surf.receiver_readiness.v1"
            assert native["status"] == "ready"
            assert native["source"] == "hackrf-native"
            assert native["reason"] is None
            assert native["receiver"] == {"family": "HackRF", "model": "HackRF One", "board_id": 2}
            assert abs(native["checked_at"] - time.time()) < 10
            assert native["sample_flow_verified"] is False
            assert native["raw_iq_exposed"] is False
            assert native["protocol_decoding"] == "unavailable"
            assert "start_monitoring" in native["receive_tasks"]
            assert "start_native_sweep" in native["receive_tasks"]
            assert lifecycle.read_text() == "load\ninit\nopen\nboard-id\nclose\nexit\n"

            for mode, board_id in [("no-identity", None), ("unknown-board", 123)]:
                mode_file.write_text(mode)
                unknown = await tool(client, "check_receiver")
                assert unknown["status"] == "ready"
                assert unknown["receiver"] == {
                    "family": "HackRF",
                    "model": None,
                    "board_id": board_id,
                }

            for mode, status, reason in [
                ("no-device", "no_device", "no_device"),
                ("missing-library", "library_unavailable", "library_unavailable"),
                ("inaccessible", "check_failed", "device_open_failed"),
                ("usb-error", "check_failed", "device_open_failed"),
                ("device-busy", "busy", "device_busy"),
                ("close-failed", "check_failed", "cleanup_failed"),
                ("exit-failed", "check_failed", "cleanup_failed"),
            ]:
                mode_file.write_text(mode)
                report = await tool(client, "check_receiver")
                assert report["status"] == status
                assert report["reason"] == reason
                assert report["receiver"] is None
                assert report["receive_tasks"] == []
                assert report["next_step"]

            mode_file.write_text("ready")
            assert (await tool(client, "check_receiver"))["status"] == "ready"
            assert (await tool(client, "get_receiver_status"))["status"] == "not_monitored"

    asyncio.run(exercise())
    with closing(sqlite3.connect(state / "observations.sqlite3")) as database:
        assert database.execute("SELECT COUNT(*) FROM captures").fetchone() == (0,)
        assert database.execute("SELECT COUNT(*) FROM observations").fetchone() == (0,)
