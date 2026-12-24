"""Confirm potentiometer movements without delaying the serial reader."""
from dataclasses import dataclass
from time import monotonic

MOVE_THRESHOLD = 2
REST_THRESHOLD = 3
ENDPOINT_THRESHOLD = 4
MOTION_TIMEOUT = 0.35


@dataclass
class _Channel:
    value: int | None = None
    previous_raw: int | None = None
    direction: int = 0
    last_move: float = 0.0

    def update(self, raw: int, now: float) -> int:
        raw = max(0, min(100, int(raw)))
        previous = self.previous_raw
        self.previous_raw = raw
        if previous is None or self.value is None:
            self.value = raw
            return raw

        # An isolated jump must not move the accepted value. Of two reports
        # beyond the anchor, the one closer to it is the confirmed movement.
        confirmed = sorted((previous, raw, self.value))[1]
        delta = confirmed - self.value
        if delta == 0:
            return self.value
        direction = 1 if delta > 0 else -1
        tracking = direction == self.direction and now - self.last_move <= MOTION_TIMEOUT
        threshold = MOVE_THRESHOLD if tracking else REST_THRESHOLD
        at_endpoint = confirmed in (0, 100)

        # Hold the physical stop against small fluctuations in its ADC reading.
        if self.value in (0, 100) and abs(delta) < ENDPOINT_THRESHOLD:
            return self.value

        if abs(delta) >= threshold or (at_endpoint and (tracking or abs(delta) >= ENDPOINT_THRESHOLD)):
            self.value = confirmed
            self.direction = direction
            self.last_move = now
        return self.value


class PotFilter:
    """Three independent hysteresis channels; one instance per COM connection."""

    def __init__(self):
        self._channels = [_Channel() for _ in range(3)]

    def update(self, values):
        if len(values) != 3:
            raise ValueError("Expected exactly three potentiometers")
        now = monotonic()
        return [channel.update(value, now)
                for channel, value in zip(self._channels, values)]
