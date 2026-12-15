"""One bounded monitoring worker; durable status and alerts live in SQLite."""

from __future__ import annotations

import argparse
import json
import signal
import sqlite3
import threading
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from surf_analysis.inspection import SYNTHETIC_KINDS
from surf_analysis.observation_store import ObservationRepository
from surf_analysis.observations import integer, number
from surf_analysis.sweep import plan_centers
from surf_analysis.watch import FrequencyWatch

from .collector import REPO_ROOT, CaptureReservation, collect, observation_db_path, reserve_capture
from .receiver_lease import ReceiverSession
from .receiver_readiness import ReceiverSource, check_receiver

MAX_MONITOR_SECONDS = 3600


class ReceiverController:
    def __init__(
        self,
        repository: ObservationRepository,
        binary: Path | None = None,
        lock_path: Path | None = None,
        *,
        session: ReceiverSession | None = None,
    ) -> None:
        self.session = session
        self.repository = repository
        self.binary = binary or REPO_ROOT / "target/release/surf-rf"
        self.lock_path = lock_path
        self._mutex = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._run_id: str | None = None
        self._closed = False

    def check_receiver(self, source: ReceiverSource = "hackrf-native") -> dict[str, Any]:
        with self._mutex:
            if self._closed:
                raise RuntimeError("receiver controller is closed")
        return check_receiver(self.binary, source, self.lock_path)

    def start_monitoring(
        self,
        center_freq_hz: int,
        duration_seconds: float = 60,
        source: str = "hackrf-native",
        *,
        watch: FrequencyWatch | None = None,
        inspect_frequency_hz: int | None = None,
        inspect_bandwidth_hz: int = 20000,
        simulated_inspection_kind: str | None = None,
    ) -> dict[str, Any]:
        integer(center_freq_hz, "center_freq_hz", 0, 6_000_000_000)
        number(duration_seconds, "duration_seconds", 0.1, MAX_MONITOR_SECONDS)
        settings: dict[str, Any] = dict(
            center_freq_hz=center_freq_hz,
            sample_rate_hz=8_000_000,
            fft_size=2048,
            burst_threshold_db=18.0,
            dc_suppression_bins=5,
            observation_min_detections=3,
            observation_confirm_snr_db=30.0,
        )
        if inspect_frequency_hz is not None:
            if watch is not None:
                raise ValueError("inspection and watch cannot share a session")
            settings.update(
                inspect_frequency_hz=inspect_frequency_hz, inspect_bandwidth_hz=inspect_bandwidth_hz
            )
        if simulated_inspection_kind is not None:
            if source != "simulated" or inspect_frequency_hz is None:
                raise ValueError("synthetic fixture requires simulated inspection")
            if simulated_inspection_kind not in SYNTHETIC_KINDS:
                raise ValueError("unknown synthetic inspection fixture")
            settings["simulated_inspection_kind"] = simulated_inspection_kind
        if watch is not None:
            # Keep the complete watch interval inside the conservative usable band,
            # outside the DC mask. These bounds match the fixed settings above.
            distance = abs(watch.frequency_hz - center_freq_hz)
            if distance + watch.tolerance_hz > 3_000_000 or distance - watch.tolerance_hz <= 25_000:
                raise ValueError("watch overlaps the DC mask or falls outside usable bandwidth")
        return self._start_capture(settings, duration_seconds, source, watch)

    def start_frequency_watch(
        self,
        rule: FrequencyWatch,
        duration_seconds: float = 1200,
        source: str = "hackrf-native",
    ) -> dict[str, Any]:
        # The simulator emits a known tone 55 kHz below its center. Align narrow
        # simulated watches with it, without moving the DC mask into the rule.
        distance = 55_000 if source == "simulated" and rule.tolerance_hz < 30_000 else 500_000
        offset = distance if rule.frequency_hz <= 6_000_000_000 - distance else -distance
        return self.start_monitoring(
            rule.frequency_hz + offset, duration_seconds, source, watch=rule
        )

    def start_signal_inspection(
        self,
        frequency_hz: int,
        duration_seconds: float = 15,
        channel_bandwidth_hz: int = 20000,
        source: str = "hackrf-native",
        simulated_inspection_kind: str | None = None,
    ) -> dict[str, Any]:
        integer(frequency_hz, "frequency_hz", 0, 6_000_000_000)
        offset = 500000 if frequency_hz <= 5_999_500_000 else -500000
        return self.start_monitoring(
            frequency_hz + offset,
            duration_seconds,
            source,
            inspect_frequency_hz=frequency_hz,
            inspect_bandwidth_hz=channel_bandwidth_hz,
            simulated_inspection_kind=simulated_inspection_kind,
        )

    def start_wide_inspection(
        self,
        frequency_hz: int,
        duration_seconds: float = 60,
        span_hz: int = 200_000,
        source: str = "hackrf-native",
        tuning_offset_hz: int | None = None,
        *,
        live: bool = False,
    ) -> dict[str, Any]:
        integer(frequency_hz, "frequency_hz", 1_000_000, 6_000_000_000)
        integer(span_hz, "span_hz", 100_000, 200_000)
        if not 1_000_000 + span_hz / 2 <= frequency_hz <= 6_000_000_000 - span_hz / 2:
            raise ValueError("wide span must lie within 1 MHz..6 GHz")
        number(duration_seconds, "duration_seconds", 1, 300)
        if tuning_offset_hz is None:
            offset = 500_000 if frequency_hz <= 5_999_500_000 else -500_000
        else:
            offset = integer(tuning_offset_hz, "tuning_offset_hz", -2_000_000, 2_000_000)
        if not span_hz / 2 + 25_000 < abs(offset) < 3_000_000 - span_hz / 2:
            raise ValueError("tuning offset overlaps DC or filter edges")
        if not 1_000_000 <= frequency_hz + offset <= 6_000_000_000:
            raise ValueError("tuner frequency must lie within 1 MHz..6 GHz")
        settings = dict(
            center_freq_hz=frequency_hz + offset,
            sample_rate_hz=8_000_000,
            fft_size=4096,
            burst_threshold_db=18.0,
            dc_suppression_bins=5,
            observation_min_detections=3,
            observation_confirm_snr_db=30.0,
            wide_frequency_hz=frequency_hz,
            wide_span_hz=span_hz,
        )
        return self._start_capture(settings, duration_seconds, source, None, live=live)

    def start_native_sweep(
        self,
        start_freq_hz: int,
        end_freq_hz: int,
        duration_seconds: float = 1200,
        dwell_seconds: float = 2,
        source: str = "hackrf-native",
        sample_rate_hz: int = 8_000_000,
        *,
        scan_seconds: float | None = None,
        target_signal_seconds: float | None = None,
    ) -> dict[str, Any]:
        number(duration_seconds, "duration_seconds", 1, 1800)
        if (scan_seconds is None) != (target_signal_seconds is None):
            raise ValueError("adaptive sweep requires scan and target seconds together")
        if scan_seconds is None:
            number(dwell_seconds, "dwell_seconds", 1, 10)
        else:
            number(scan_seconds, "scan_seconds", 0.25, 2)
            target_signal_seconds = number(target_signal_seconds, "target_signal_seconds", 0.1, 10)
            number(dwell_seconds - scan_seconds, "hold_seconds", 0.5, 5)
            if sample_rate_hz != 8_000_000 or dwell_seconds > 10:
                raise ValueError("adaptive sweep requires 8 MS/s and a dwell <= 10 seconds")
        integer(sample_rate_hz, "sample_rate_hz", 8_000_000, 20_000_000)
        if sample_rate_hz not in (8_000_000, 20_000_000):
            raise ValueError("sweep sample_rate_hz must be 8000000 or 20000000")
        centers, _ = plan_centers(start_freq_hz, end_freq_hz, sample_rate_hz)
        settings = dict(
            center_freq_hz=centers[0],
            sample_rate_hz=sample_rate_hz,
            fft_size=2048 if sample_rate_hz == 8_000_000 else 4096,
            burst_threshold_db=18.0,
            dc_suppression_bins=5,
            observation_min_detections=3,
            observation_confirm_snr_db=30.0,
            sweep_start_hz=start_freq_hz,
            sweep_end_hz=end_freq_hz,
            sweep_dwell_seconds=dwell_seconds,
        )
        if scan_seconds is not None:
            assert target_signal_seconds is not None
            settings.update(
                sweep_scan_seconds=scan_seconds,
                sweep_target_seconds=target_signal_seconds,
            )
        return self._start_capture(settings, duration_seconds, source, None)

    def start_adaptive_sweep(
        self,
        start_freq_hz: int,
        end_freq_hz: int,
        duration_seconds: float = 1200,
        scan_seconds: float = 0.5,
        hold_seconds: float = 5,
        target_signal_seconds: float = 5,
        source: str = "hackrf-native",
    ) -> dict[str, Any]:
        return self.start_native_sweep(
            start_freq_hz,
            end_freq_hz,
            duration_seconds,
            scan_seconds + hold_seconds,
            source,
            8_000_000,
            scan_seconds=scan_seconds,
            target_signal_seconds=target_signal_seconds,
        )

    def _start_capture(
        self,
        settings: dict[str, Any],
        duration_seconds: float,
        source: str,
        watch: FrequencyWatch | None,
        *,
        live: bool = False,
    ) -> dict[str, Any]:
        with self._mutex:
            if self._closed:
                raise RuntimeError("receiver controller is closed")
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("receiver busy: monitoring is already running")
            resources = ExitStack()
            try:
                reservation = resources.enter_context(
                    reserve_capture(
                        self.repository,
                        self.binary,
                        source,
                        settings,
                        duration_seconds,
                        watch,
                        self.lock_path,
                        live=live,
                        session=self.session,
                    )
                )
                stop = threading.Event()
                thread = threading.Thread(
                    target=self._run,
                    args=(resources, reservation, source, settings, duration_seconds, stop),
                    name="surf-monitor",
                    daemon=False,
                )
                self._run_id, self._stop, self._thread = reservation.run_id, stop, thread
                thread.start()
            except BaseException:
                resources.close()
                raise
        result = self.repository.receiver_status(reservation.run_id)
        if reservation.preview is not None:
            result["live_report_path"] = str(reservation.preview.path)
        return result

    def _run(
        self,
        resources: ExitStack,
        reservation: CaptureReservation,
        source: str,
        settings: dict[str, Any],
        duration: float,
        stop: threading.Event,
    ) -> None:
        try:
            with resources:
                collect(
                    self.repository,
                    self.binary,
                    source,
                    settings,
                    duration,
                    stop,
                    _reservation=reservation,
                )
        except Exception:
            # Never print arbitrary receiver output on the MCP stdio channel.
            # reserve_capture marks the session failed if the database is writable;
            # otherwise its heartbeat expires and readers report stale, not silence.
            pass

    def stop_monitoring(self, run_id: str) -> dict[str, Any]:
        with self._mutex:
            if self._run_id == run_id:
                self._stop.set()
        return self.repository.request_stop(run_id)

    def status(self, run_id: str | None = None) -> dict[str, Any]:
        return self.repository.receiver_status(run_id)

    def wait(self, timeout: float) -> bool:
        """Wait for this capture to finish flushing its metadata and release its lease."""
        with self._mutex:
            thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def close(self) -> None:
        with self._mutex:
            self._closed = True
            self._stop.set()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=15)
            if thread.is_alive():
                raise RuntimeError("receiver shutdown did not finish within its budget")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one bounded metadata-only frequency watch")
    parser.add_argument("--frequency-hz", type=int, required=True)
    parser.add_argument("--duration-seconds", type=float, default=60)
    parser.add_argument("--source", choices=["hackrf-native", "simulated"], default="hackrf-native")
    parser.add_argument("--tolerance-hz", type=int, default=25_000)
    parser.add_argument("--min-peak-power-dbfs", type=float, default=-60)
    parser.add_argument("--min-detected-ms", type=float, default=5)
    parser.add_argument("--cooldown-seconds", type=float, default=10)
    parser.add_argument("--baseline-run-id", help="Exclude tracks from a completed fixed run")
    parser.add_argument("--db", type=Path, default=observation_db_path())
    parser.add_argument("--rf-binary", type=Path, default=REPO_ROOT / "target/release/surf-rf")
    args = parser.parse_args()
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    controller: ReceiverController | None = None
    try:
        rule = FrequencyWatch(
            args.frequency_hz,
            args.tolerance_hz,
            args.min_peak_power_dbfs,
            args.min_detected_ms,
            args.cooldown_seconds,
            baseline_run_id=args.baseline_run_id,
        )
        controller = ReceiverController(ObservationRepository(args.db), args.rf_binary)
        run = controller.start_frequency_watch(rule, args.duration_seconds, args.source)
        print(json.dumps({"type": "watch_started", "session": run}), flush=True)
        while run["status"] in ("running", "stale") and not stop.wait(0.1):
            run = controller.status(run["run_id"])
        controller.close()
        result = controller.status(run["run_id"])
        print(
            json.dumps(
                {
                    "type": "watch_finished",
                    "session": result,
                    **controller.repository.list_alerts(run_id=run["run_id"]),
                }
            ),
            flush=True,
        )
        if result["status"] == "failed":
            raise SystemExit(1)
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("baseline "):
            parser.exit(1, f"{exc}\n")
        # Preserve the same metadata-only diagnostic boundary as the collector.
        parser.exit(
            1, f"watch failed ({type(exc).__name__}); check receiver ownership and settings\n"
        )
    finally:
        if controller is not None:
            controller.close()


if __name__ == "__main__":
    main()
