"""Run a bounded investigation through real stdio clients and simulated receivers."""

import asyncio
from pathlib import Path

import pytest
from surf_mcp.broadcast import BINARY
from test_runtime_acceptance import DEFAULT_BINARY, surf_client, tool

REQUEST = dict(
    start_freq_hz=433_050_000,
    end_freq_hz=434_790_000,
    duration_seconds=12,
    max_followups=1,
    source="simulated",
    decode=True,
)


def test_investigation_evidence_and_restart(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with asyncio.timeout(60):
            async with surf_client(DEFAULT_BINARY, tmp_path) as client:
                setup = await tool(client, "check_receiver", source="simulated")
                catalog = {row["name"]: row for row in setup["decoder_catalog"]}
                decoder = catalog["rtl_433"]["simulated_status"]
                assert decoder == setup["experimental_decode"]["status"]
                start = await tool(client, "start_investigation", **REQUEST)
                run = start["run_id"]
                assert start["status"] == "running" and run.startswith("inv-")
                job = await tool(client, "get_investigation", run_id=run, wait_seconds=45)
                assert job["status"] == "completed" and job["source"] == "simulated", job
                survey = job["sweep"]
                results = await tool(client, "get_native_sweep_results", run_id=survey["run_id"])
                assert results["session"]["source"] == "simulated"
                assert results["session"]["status"] == survey["status"] == "completed"
                assert results["covered_fraction_ever"] == survey["covered_fraction_ever"] == 1
                assert results["healthy_dwells"] == survey["healthy_dwells"] > 0
                assert job["candidates"] and job["candidates"][0]["reasons"]
                wide, narrow, decode = job["steps"]
                assert [wide["kind"], narrow["kind"], decode["kind"]] == [
                    "wide",
                    "narrow",
                    "decode",
                ]
                for step, getter in [
                    (wide, "get_wide_inspection"),
                    (narrow, "get_signal_inspection"),
                ]:
                    peak = job["candidates"][step["candidate_index"]]
                    assert step["frequency_hz"] == peak["frequency_hz"]
                    child = await tool(client, getter, run_id=step["run_id"])
                    assert child["session"]["status"] == step["status"] == "completed"
                    assert child["session"]["sample_flow_verified"]
                    assert child["inspection"]["source"] == "simulated"
                    assert child["inspection"]["frequency_hz"] == step["target_hz"]
                    if step["kind"] == "wide":
                        assert child["waterfall"]["available"]
                    else:
                        assert child["inspection"]["modulation_guess"] == "OOK_LIKE"

                assert decode["decoder"] == "rtl_433"
                if decoder == "ready":
                    assert decode["status"] == "completed" and decode["target_hz"] is None
                    assert decode["details"]["decode_outcome"] == "decoded_candidate"
                    probe = await tool(client, "get_decode_probe", run_id=decode["run_id"])
                    assert probe["mode"] == "discovery" and probe["source"] == "simulated"
                    assert probe["status"] == "completed" and probe["sample_flow_verified"]
                    good, corrupt = probe["windows"]
                    assert good["outcome"] == "decoded_candidate"
                    assert good["candidate_fields"][0]["model"] == "Acurite-Tower"
                    assert corrupt["outcome"] == "no_message" and not corrupt["candidate_fields"]
                else:
                    assert decoder == decode["status"] == "unavailable" and not decode.get("run_id")

                path = Path(job["report_path"])
                assert path.parent == tmp_path.resolve() / "investigation-reports"
                html = path.read_text(encoding="utf-8")
                assert run in html and "Simulated" in html
                assert '<section class="embedded-waterfall">' in html
                assert '<button class="play">Replay</button>' in html
                assert "bins" not in wide and "rows" not in wide
                for item in [survey, wide, narrow, decode]:
                    if item["status"] == "unavailable":
                        continue
                    report = Path(item["report_path"])
                    assert report.is_file() and report.name in html

            async with surf_client(DEFAULT_BINARY, tmp_path) as restarted:
                assert await tool(restarted, "get_investigation") == job
                assert await tool(restarted, "get_investigation", run_id=run) == job
                reranked = await tool(
                    restarted, "get_native_sweep_results", run_id=survey["run_id"], rank_limit=2
                )
                assert reranked["ranked_candidates"] == job["candidates"][:2]
                assert path.read_text(encoding="utf-8") == html

    asyncio.run(exercise())


@pytest.mark.skipif(not BINARY.exists(), reason="build --release -p surf-rf --example broadcast")
def test_investigation_waterfall_and_fm_rds(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with asyncio.timeout(45), surf_client(DEFAULT_BINARY, tmp_path) as client:
            # Both simulated tones from the first tuning are offset from the 97.3 MHz channel.
            request = dict(REQUEST, start_freq_hz=97_160_000, end_freq_hz=97_660_000)
            run = (await tool(client, "start_investigation", **request))["run_id"]
            preview = await tool(
                client, "get_investigation", run_id=run, wait_seconds=15, until_preview=True
            )
            wide = preview["steps"][0]
            assert wide["kind"] == "wide" and wide["status"] == preview["status"] == "running"
            assert "Live waterfall" in Path(wide["live_report_path"]).read_text()
            job = await tool(client, "get_investigation", run_id=run, wait_seconds=25)
            decode = job["steps"][-1]
            assert job["status"] == decode["status"] == "completed"
            assert decode["decoder"] == "fm-rds"
            peak = job["candidates"][decode["candidate_index"]]["frequency_hz"]
            assert 0 < abs(peak - 97_300_000) <= 75_000
            child = await tool(client, "get_broadcast", run_id=decode["run_id"])
            assert child["source"] == "simulated" and child["application"] == "fm-rds"
            assert child["frequency_hz"] == decode["target_hz"] == 97_300_000
            assert child["result"]["program_service"] == "SURF FM"
            assert child["result"]["pi_code"] == "C0DE"

    asyncio.run(exercise())


def test_investigation_busy_and_stop(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with (
            asyncio.timeout(25),
            surf_client(DEFAULT_BINARY, tmp_path) as client,
            surf_client(DEFAULT_BINARY, tmp_path / "peer") as peer,
        ):
            start = await tool(client, "start_investigation", **REQUEST)
            run = start["run_id"]
            competing = await peer.call_tool("start_investigation", REQUEST)
            assert competing.isError and "busy" in competing.model_dump_json().lower()
            assert (await tool(peer, "check_receiver", source="simulated"))["status"] == "busy"
            stop = await tool(client, "stop_monitoring", run_id=run)
            assert stop["run_id"] == run and stop["status"] == "stopping"
            job = await tool(client, "get_investigation", run_id=run, wait_seconds=15)
            assert job["status"] == "cancelled"
            assert (await tool(peer, "check_receiver", source="simulated"))["status"] == "simulated"

    asyncio.run(exercise())
