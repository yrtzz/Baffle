"""Suppress ADC jitter for each AudioMeter potentiometer without adding sleeps.

The last *accepted* setting is the anchor; repeated noise does not move it.
Small movements in the same direction are accumulated; a direction change
needs a larger delta to prevent oscillation when ADC noise spans +/-2%.
"""
from dataclasses import dataclass

MOVE_THRESHOLD = 3
REVERSE_THRESHOLD = 5
ENDPOINT_CONFIRM = 2


@dataclass
class _Channel:
    value: int | None = None
    direction: int = 0
    endpoint: int | None = None
    endpoint_count: int = 0

    def update(self, raw: int) -> int:
        raw = max(0, min(100, int(raw)))
        if self.value is None:
            self.value = raw
            return raw

        # At the physical ends allow reaching exactly 0 or 100 even if
        # the last increment is under the deadband. A single noisy endpoint
        # report is not enough for this special case.
        if raw in (0, 100) and raw != self.value:
            if raw == self.endpoint:
                self.endpoint_count += 1
            else:
                self.endpoint, self.endpoint_count = raw, 1
        else:
            self.endpoint, self.endpoint_count = None, 0

        delta = raw - self.value
        if delta == 0:
            return self.value
        direction = 1 if delta > 0 else -1
        threshold = (REVERSE_THRESHOLD
                     if self.direction and direction != self.direction
                     else MOVE_THRESHOLD)

        if abs(delta) >= threshold or self.endpoint_count >= ENDPOINT_CONFIRM:
            self.value = raw
            self.direction = direction
            self.endpoint, self.endpoint_count = None, 0
        return self.value


class PotFilter:
    """Three independent hysteresis channels; one instance per COM connection."""

    def __init__(self):
        self._channels = [_Channel() for _ in range(3)]

    def update(self, values):
        if len(values) != 3:
            raise ValueError("Expected exactly three potentiometers")
        return [channel.update(value)
                for channel, value in zip(self._channels, values)]
