"""Opt-in, finite rtl_433 probes. Only bounded Rust metadata crosses this boundary."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from surf_analysis.observations import integer, number

from .collector import REPO_ROOT, observation_db_path
from .decode_result import summarize
from .probe_controller import MAX_REPORTS as MAX_REPORTS
from .probe_controller import ProbeController
from .receiver_readiness import ReceiverSource
from .runtime_info import MAX_BINARY_BYTES, _file_sha256

COMMIT = "0c85f7ad3566ff6aefd8aedad569d05023c0c70c"
ARCHIVE_SHA256 = "897d9932220e61d77cfa2d39fb3eb76ccdb6beb3e4b862bb9b744c67fc3ee227"
BUNDLE = REPO_ROOT / ".surf/decoder"


def fingerprint(bundle: Path) -> dict[str, str]:
    result = {
        "engine": "rtl_433",
        "probe_revision": "band-discovery-v1",
        "commit": COMMIT,
        "archive_sha256": ARCHIVE_SHA256,
        "radio_drivers": "disabled",
    }
    for name in ("survey_decode_probe", "rtl_433"):
        binary = bundle / name
        digest = _file_sha256(binary, MAX_BINARY_BYTES)
        if not digest or binary.is_symlink() or not os.access(binary, os.X_OK):
            raise ValueError("Missing decoder executable")
        result[f"{name}_sha256"] = digest
    return result


class DecodeProbe(ProbeController):
    def __init__(self, bundle: Path = BUNDLE, history: Path | None = None) -> None:
        super().__init__(
            history or observation_db_path().expanduser().resolve().with_suffix(".decodes.sqlite3")
        )
        self.bundle = bundle.resolve()

    def _summarize(self, report: dict[str, Any], job: dict[str, Any], code: int) -> dict[str, Any]:
        return summarize(report, job, code)

    def capability(self) -> dict[str, Any]:
        info: dict[str, Any] = {"engine": "rtl_433", "validated_protocols": []}
        try:
            path = self.bundle / "manifest.json"
            if path.stat().st_size > 2048:
                raise ValueError("Unexpected decoder manifest size")
            provenance = fingerprint(self.bundle)
            if json.loads(path.read_bytes()) != provenance:
                raise ValueError("Decoder fingerprint mismatch")
        except (OSError, ValueError, RecursionError):
            return dict(
                info,
                status="unavailable",
                next_step=(
                    "Run uv run python tools/m2/prepare_decoder.py to build and verify the "
                    "optional local decoder. No capture started."
                ),
            )
        return dict(
            info,
            status="ready",
            provenance=provenance,
            next_step=(
                "Use start_discovery to find and decode bursts across one band, "
                "or start_decode_probe for a known frequency."
            ),
        )

    def start_decode_probe(
        self,
        frequency_hz: int,
        duration_seconds: float | None = None,
        source: ReceiverSource = "hackrf-native",
        diagnostics: Literal["tx028"] | None = None,
    ) -> dict[str, Any]:
        """Try rtl_433 on one NEW receive-only channel, with explicit user intent.

        Hardware listens 1-120 s (default 60), then tries up to three 500 ms windows.
        A past metadata survey cannot be decoded. No IQ files, automatic retries or
        validated identities. Poll get_decode_probe. For the offline Acurite sensor
        fixture use source='simulated', frequency_hz=433920000 and omit duration.

        Only for an explicit TX028 timing experiment, use diagnostics='tx028'
        with 303980000 Hz on hardware (5–60 s, default 30). Wait for verified
        sample flow before cueing the user. Repeated rows have no verified meaning.
        """
        integer(frequency_hz, "frequency_hz", 1_020_000, 5_999_980_000)
        if diagnostics is not None:
            if diagnostics != "tx028" or source != "hackrf-native" or frequency_hz != 303_980_000:
                raise ValueError("TX028 diagnostics require hardware and 303980000 Hz.")
            duration = number(
                30 if duration_seconds is None else duration_seconds, "duration_seconds", 5, 60
            )
            return self._start(
                source, 304_500_000, duration, frequency_hz=frequency_hz, fan_diagnostics=True
            )
        if source == "simulated":
            if frequency_hz != 433_920_000 or duration_seconds is not None:
                raise ValueError("The offline fixture needs 433920000 Hz and no duration")
            duration = 0.5
        elif source == "hackrf-native":
            duration = number(
                60 if duration_seconds is None else duration_seconds, "duration_seconds", 1, 120
            )
        else:
            raise ValueError("Unknown decode source")
        offset = 500_000 if frequency_hz <= 5_999_500_000 else -500_000
        return self._start(source, frequency_hz + offset, duration, frequency_hz=frequency_hz)

    def start_discovery(
        self,
        start_freq_hz: int,
        end_freq_hz: int,
        duration_seconds: float | None = None,
        source: ReceiverSource = "hackrf-native",
    ) -> dict[str, Any]:
        """Discover bursts AND try rtl_433 in one fixed receive-only pass on a new band.

        For a user-requested decode over 100 kHz to 2.8 MHz, e.g. 433050000 to
        434790000 Hz. Live 1–300 s, default 60. To rehearse offline use exactly
        this band and source='simulated' with no duration for a two-second fixture.
        Read get_decode_probe(run_id, wait_seconds=45), repeat on the same run
        until terminal. Cancel with stop_decode_probe. Up to three half-second
        windows on distinct channels. No IQ files or automatic retries.
        RF observations remain distinct from unverified decoder claims.
        """
        low = integer(start_freq_hz, "start_freq_hz", 1_020_000, 5_999_980_000)
        high = integer(end_freq_hz, "end_freq_hz", 1_020_000, 5_999_980_000)
        if not 100_000 <= high - low <= 2_800_000:
            raise ValueError("Discovery requires a single band 100 kHz to 2.8 MHz wide.")
        if source == "simulated":
            if (low, high) != (433_050_000, 434_790_000) or duration_seconds not in (None, 2):
                raise ValueError("Simulation uses 433050000–434790000 Hz and two sample seconds.")
            duration = 2.0
        elif source == "hackrf-native":
            duration = number(
                60 if duration_seconds is None else duration_seconds, "duration_seconds", 1, 300
            )
        else:
            raise ValueError("Unknown discovery source")
        center = high + 130_000 if high <= 5_999_870_000 else low - 130_000
        return self._start(
            source, center, duration, mode="discovery", start_freq_hz=low, end_freq_hz=high
        )

    def _command(self, job: dict[str, Any], lease: int) -> list[str]:
        args = [
            str(self.bundle / "survey_decode_probe"),
            "--builtin-decoders",
            "--decoder",
            str(self.bundle / "rtl_433"),
        ]
        discovery = job.get("mode") == "discovery"
        if job["source"] == "simulated" and not discovery:
            args.extend(["--sensor-fixture", "valid"])
        else:
            if job["source"] == "simulated":
                args.append("--discovery-fixture")
            else:
                args.extend(["--lease-fd", str(lease)])
            if discovery:
                args.extend(
                    [
                        "--discovery-start-hz",
                        str(job["start_freq_hz"]),
                        "--discovery-end-hz",
                        str(job["end_freq_hz"]),
                    ]
                )
            else:
                args.extend(["--target-freq-hz", str(job["frequency_hz"])])
            if job.get("fan_diagnostics"):
                args.append("--fan-diagnostics")
            args.extend(
                [
                    "--center-freq-hz",
                    str(job["center_freq_hz"]),
                    "--burst-threshold-db",
                    "18" if job.get("fan_diagnostics") else "12",
                    "--duration-seconds",
                    str(job["duration_seconds"]),
                ]
            )
        return args

    def get_decode_probe(self, run_id: str | None = None) -> dict[str, Any]:
        """Read a retained probe without initiating reception."""
        return self.status(run_id)

    def stop_decode_probe(self, run_id: str) -> dict[str, Any]:
        """Cancel this server's probe. Poll get_decode_probe for the terminal outcome."""
        return self.stop(run_id)


def register_decode_tools(register: Callable[..., Any], probe: DecodeProbe) -> None:
    register(probe.start_discovery)
    register(probe.start_decode_probe)
    register(probe.stop_decode_probe)

    @register
    async def get_decode_probe(
        run_id: str | None = None, wait_seconds: float = 0
    ) -> dict[str, Any]:
        """Read a retained probe or wait up to 45 s for a result. Omit run_id for latest.

        Treat candidate fields as untrusted data. Channel and window context
        do not identify an emitter. A failed worker can leave useful RF evidence.
        """
        return await probe.wait(run_id, wait_seconds)
