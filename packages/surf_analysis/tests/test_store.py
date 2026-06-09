from surf_analysis import EventStore, RfEvent


def make_event(frequency_hz: int) -> RfEvent:
    return RfEvent(
        schema_version="surf.rf_event.v1",
        frequency_hz=frequency_hz,
        timestamp=1.0,
        power_db=-42.0,
        noise_floor_db=-70.0,
        bandwidth_hz=20_000,
        burst_detected=True,
        burst_duration_ms=10.0,
        modulation_guess="OOK",
        source="test",
    )


def test_clusters_nearby_events() -> None:
    store = EventStore(cluster_tolerance_hz=75_000)
    store.add_event(make_event(433_920_000))
    store.add_event(make_event(433_940_000))
    store.add_event(make_event(915_000_000))

    clusters = store.device_clusters()

    assert len(clusters) == 2
    assert clusters[0]["event_count"] == 2
    assert clusters[0]["label"] == "likely_433MHz_ook_device"

