"""Controlled survey pairs with explicit exposure, health and pruning."""

import asyncio
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from surf_analysis.history import compare_native_sweeps
from surf_analysis.labels import SignalLabels
from surf_analysis.observation_store import ObservationRepository, Retention

SETTINGS = dict(
    center_freq_hz=303_500_000,
    sample_rate_hz=8_000_000,
    fft_size=2048,
    burst_threshold_db=18,
    dc_suppression_bins=5,
    observation_min_detections=3,
    observation_confirm_snr_db=30,
    sweep_start_hz=303_000_000,
    sweep_end_hz=305_000_000,
    sweep_dwell_seconds=1,
)
SAMPLES = 3906 * 2048
BASE = 303_980_000


def sweep(
    repo: ObservationRepository,
    *visits: list[int],
    bad: int | None = None,
    limited: bool = False,
    threshold: float = 18,
    source: str = "simulated",
) -> str:
    """Insert controlled metadata only, including for hardware-shaped fixtures."""
    settings = SETTINGS | {"burst_threshold_db": threshold}
    run_id = repo.start_capture(source, settings, len(visits))
    receiver = dict(
        received_samples=SAMPLES if source == "hackrf" else 0,
        dropped_samples=0,
        invalid_transfers=0,
        queue_high_water_blocks=0,
    )
    common = dict(
        capture_id=run_id + "-fixture",
        receiver=receiver,
        omitted_regions=int(limited),
        suppressed_tracks=0,
        suppressed_detections=0,
        track_capacity_evictions=0,
    )
    for i, frequencies in enumerate(visits):
        start = repo.clock() - len(visits) + i
        candidates = [
            dict(
                observation_id=index,
                first_seen=start + 0.1,
                last_seen=start + 0.2,
                frequency_hz=frequency,
                detected_time_ms=100,
                detection_count=100,
                mean_bandwidth_hz=12_000,
                peak_power_dbfs=-30 - index,
                mean_noise_floor_dbfs=-80,
                activity="brief",
                modulation_guess="UNKNOWN",
            )
            for index, frequency in enumerate(frequencies, 1)
        ]
        repo.add_sweep_dwell(
            run_id,
            dict(
                **common,
                schema_version="surf.sweep_dwell.v1",
                source=source,
                sequence=i,
                center_index=i % 2,
                cycle_index=i // 2,
                started_at=start,
                ended_at=start + 1,
                center_freq_hz=303_500_000 + (i % 2) * 1_000_000,
                usable_start_hz=303_000_000,
                usable_end_hz=305_000_000,
                dc_exclusion_hz=50_000,
                requested_dwell_seconds=1,
                settled_samples=0,
                processed_frames=3906,
                processed_samples=SAMPLES,
                coverage_valid=i != bad,
                sample_discontinuities=int(i == bad),
                confirmed_tracks=len(candidates),
                candidates=candidates,
            ),
        )
    repo.finish_capture(
        run_id,
        "completed",
        dict(
            **common,
            type="capture_summary",
            status="completed",
            elapsed_seconds=len(visits),
            processed_frames=3906 * len(visits),
            processed_samples=SAMPLES * len(visits),
            emitted_observations=0,
            unwritten_final_observations=0,
            output_incomplete=False,
            drop_accounting="host_queue_only" if source == "hackrf" else "unavailable",
            sample_discontinuities=int(bad is not None),
            confirmed_tracks=sum(map(len, visits)),
        ),
    )
    return run_id


def test_comparison_links_to_observations_and_measures_healthy_sample_time(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    old = sweep(repo, [BASE, 304_180_000], [])
    new = sweep(repo, [BASE + 2000, 304_280_000], [])
    report = compare_native_sweeps(repo, old, new)
    assert report["status"] == "compared"
    assert report["same_tuning_covered_fraction"] == 1
    assert report["counts"] == {"recurring": 1, "newly_observed": 1, "earlier_only": 1}
    rows = {row["outcome"]: row for row in report["findings"]}
    assert rows["recurring"]["later"]["peak_episode"]["episode_id"] == "dwell:0:track:1"
    assert rows["recurring"]["earlier"]["peak_episode"]["frequency_hz"] == BASE
    assert rows["newly_observed"]["earlier"]["healthy_seconds"] == SAMPLES * 2 / 8_000_000
    assert rows["newly_observed"]["earlier"]["peak_episode"] is None
    assert rows["earlier_only"]["later"]["healthy_visits"] == 2
    second = compare_native_sweeps(repo, old, new, limit=1, offset=1)
    assert second["has_more"] and second["total_bins"] == 3
    assert second["findings"] == [rows["recurring"]]
    assert compare_native_sweeps(repo, new, old)["status"] == "incompatible"
    with pytest.raises(ValueError):
        compare_native_sweeps(repo, new, new)


def test_unequal_or_censored_coverage_never_promotes_unmatched_bins(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    short = sweep(repo, [])
    limited = sweep(repo, [], [], limited=True)
    missing = sweep(repo, [BASE], bad=0)
    later = sweep(repo, [BASE], [303_550_000])
    report = compare_native_sweeps(repo, short, later)
    rows = {row["exposure_frequency_hz"]: row for row in report["findings"]}
    assert rows[BASE]["reason"] == "unequal_listening_time"
    # Exactly 50 kHz from the first tuning is still excluded by the DC mask.
    assert rows[303_550_000]["earlier"]["healthy_visits"] == 0
    assert rows[303_550_000]["reason"] == "no_shared_healthy_tuning"
    assert report["counts"] == {"inconclusive": 2}
    assert compare_native_sweeps(repo, limited, later)["counts"] == {"inconclusive": 2}
    assert compare_native_sweeps(repo, missing, later)["status"] == "insufficient_coverage"
    quiet = sweep(repo, [])
    assert compare_native_sweeps(repo, short, quiet)["findings"] == []


def test_changed_settings_source_or_drift_across_bin_edge(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    old = sweep(repo, [303_999_000])
    new = sweep(repo, [304_001_000])
    changed = sweep(repo, [BASE], threshold=14)
    assert compare_native_sweeps(repo, old, new)["counts"] == {"inconclusive": 2}
    assert compare_native_sweeps(repo, old, changed)["differences"] == ["burst_threshold_db"]


def test_same_episode_id_and_frequency_cannot_bridge_sources(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    first = sweep(repo, [BASE])
    labels = SignalLabels(repo)
    saved = labels.save(first, "dwell:0:track:1", "Simulator")
    other = sweep(repo, [BASE], source="hackrf")
    assert compare_native_sweeps(repo, first, other)["differences"] == ["source"]
    assert "Simulator" not in str(repo.signal_episodes(other))
    second = labels.save(other, "dwell:0:track:1", "Other")
    assert second["label_id"] != saved["label_id"]
    assert {r["user_label"]: r["evidence"]["source"] for r in labels.list()["labels"]} == {
        "Simulator": "simulated",
        "Other": "hackrf",
    }


def test_pruning_blocks_comparison_but_keeps_annotation_snapshot(tmp_path: Path) -> None:
    clock = [1000.0]
    repo = ObservationRepository(
        tmp_path / "obs.db", Retention(max_age_seconds=30), lambda: clock[0]
    )
    old = sweep(repo, [BASE], [])
    labels = SignalLabels(repo)
    saved = labels.save(old, "dwell:0:track:1", "Workshop")
    clock[0] += 29
    new = sweep(repo, [BASE], [])
    assert compare_native_sweeps(repo, old, new)["reason"] == "incomplete_or_pruned_history"
    clock[0] += 2
    assert compare_native_sweeps(repo, old, new)["status"] == "unavailable"
    assert labels.list()["labels"][0]["evidence"] == saved["evidence"]
    assert saved["evidence"]["source"] == "simulated"
    assert saved["evidence"]["frequency_hz"] == BASE


def test_labels_require_healthy_evidence_and_bound_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("surf_analysis.labels.MAX_LABELS", 1)
    repo = ObservationRepository(tmp_path / "obs.db")
    run_id = sweep(repo, [BASE, 304_280_000], [BASE], bad=1)
    labels = SignalLabels(repo)
    for invalid in ("", " ", "a" * 81, "text\n"):
        with pytest.raises(ValueError):
            labels.save(run_id, "dwell:0:track:1", invalid)
    for episode in ("dwell:0:track:9", "dwell:1:track:1"):
        with pytest.raises(ValueError):
            labels.save(run_id, episode, "Missing")
    saved = labels.save(run_id, "dwell:0:track:1", "Workshop")
    assert labels.save(run_id, "dwell:0:track:1", "Bench")["label_id"] == saved["label_id"]
    with pytest.raises(ValueError, match="full"):
        labels.save(run_id, "dwell:0:track:2", "Other")
    assert [row["user_label"] for row in labels.list()["labels"]] == ["Bench"]
    assert labels.delete(saved["label_id"])["deleted"]
    assert not labels.delete(saved["label_id"])["deleted"]
    assert repo.signal_episodes(run_id)["total_episode_count"] == 2


def test_mcp_comparison_and_labels_across_restart(tmp_path: Path) -> None:
    repo = ObservationRepository(tmp_path / "obs.db")
    old = sweep(repo, [])
    new = sweep(repo, [BASE])
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "surf_mcp.server"],
        env={
            "SURF_OBSERVATION_DB_PATH": str(repo.path),
            "SURF_DB_PATH": str(tmp_path / "legacy.db"),
            "SURF_RECEIVER_LOCK_PATH": os.environ["SURF_RECEIVER_LOCK_PATH"],
        },
    )

    async def exercise() -> None:
        async with asyncio.timeout(20):
            async with stdio_client(params) as streams, ClientSession(*streams) as client:
                await client.initialize()
                report = await client.call_tool(
                    "compare_native_sweeps",
                    {
                        "earlier_run_id": old,
                        "later_run_id": new,
                    },
                )
                assert not report.isError, report.content
                finding = report.structuredContent["findings"][0]
                assert finding["outcome"] == "newly_observed"
                saved = await client.call_tool(
                    "save_signal_label",
                    {
                        "run_id": new,
                        "episode_id": finding["later"]["peak_episode"]["episode_id"],
                        "label": "Bench",
                    },
                )
                assert not saved.isError, saved.content
            async with stdio_client(params) as streams, ClientSession(*streams) as restarted:
                await restarted.initialize()
                result = await restarted.call_tool("list_signal_labels", {})
                label = result.structuredContent["labels"][0]
                assert label["user_label"] == "Bench"
                assert label["evidence"] == saved.structuredContent["evidence"]
                response = await restarted.call_tool(
                    "delete_signal_label", {"label_id": label["label_id"]}
                )
                assert response.structuredContent["deleted"]

    asyncio.run(exercise())
