"""One metadata-only frequency rule per monitoring session."""

from dataclasses import dataclass

from .observations import integer, number


@dataclass(frozen=True)
class FrequencyWatch:
    frequency_hz: int
    tolerance_hz: int = 25_000
    min_peak_power_dbfs: float = -60.0
    min_detected_ms: float = 5.0
    cooldown_seconds: float = 10.0

    def __post_init__(self) -> None:
        integer(self.frequency_hz, "frequency_hz", 0, 6_000_000_000)
        integer(self.tolerance_hz, "tolerance_hz", 1, 250_000)
        if not 0 <= self.frequency_hz - self.tolerance_hz:
            raise ValueError("watch range extends below zero")
        if self.frequency_hz + self.tolerance_hz > 6_000_000_000:
            raise ValueError("watch range exceeds receiver tuning range")
        number(self.min_peak_power_dbfs, "min_peak_power_dbfs", -300, 0)
        number(self.min_detected_ms, "min_detected_ms", 0.001, 3_600_000)
        number(self.cooldown_seconds, "cooldown_seconds", 0.1, 3600)
