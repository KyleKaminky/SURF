from surf_mcp.survey_manager import frames_for_dwell, plan_center_frequencies


def test_plans_single_center_when_span_fits_sample_rate() -> None:
    assert plan_center_frequencies(433_000_000, 435_000_000, 2_000_000) == [434_000_000]


def test_plans_multiple_centers_for_wide_span() -> None:
    centers = plan_center_frequencies(100_000_000, 106_000_000, 2_000_000)

    assert centers[0] == 101_000_000
    assert centers[-1] == 105_000_000
    assert len(centers) > 1


def test_converts_dwell_seconds_to_fft_frames() -> None:
    assert frames_for_dwell(1.0, sample_rate_hz=2_000_000, fft_size=2048) == 976

