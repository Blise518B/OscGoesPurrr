# OscGoesPurrr - Per-feature send gating for the Buttplug dispatch loop
"""FeatureSendGate — the pure decision core of HapticEngine.async_worker.

The engine loop runs a pass the moment a target changes, for low latency,
but no single motor may be commanded faster than its cap, out of order, or
redundantly. Those rules used to live inline in the loop's three dispatch
branches (legacy device-wide vibrate, linear, continuous), each hand-rolling
the same check-then-record bookkeeping across three dicts. This class owns
that state and the decisions over it, so the invariants are testable
without a connection, a loop, or the buttplug package:

* **In-flight guard** — at most one fire-and-forget send per feature; while
  one is pending the loop holds the newest value for a later tick
  (latest-wins, naturally coalesced).
* **Rate cap** — fire-and-forget removed the natural backpressure of
  awaiting each ack, so consecutive sends per feature are spaced by an
  explicit interval (HAPTIC_MAX_SEND_HZ by default; linear actuators pass
  their lower LINEAR_MAX_SEND_HZ cadence). The first send after a quiet
  gap is never delayed — step/edge latency is untouched.
* **Change / delta gate** — continuous outputs only send when the routed
  value differs from what was last *sent*; linear positions only when the
  sleeve would move at least `min_delta` from the last sent position, so a
  held or resting stroke goes quiet instead of re-commanding the same spot.
* **Record-on-grant** — a granted send records the value and timestamp
  atomically; a denial leaves state untouched so the newest value is
  retried on the next tick. The loop never updates the books by hand.
* **What one Bluetooth link carries** (`try_paced`, a toy's motors; 2026-12-07,
  a Lovense Gemini ran a minute behind after a long touch). Windows
  takes a Bluetooth write in a millisecond however far behind the link is
  and queues the rest unseen, and the toy server answers OK on enqueue, so
  nothing upstream ever learns of a backlog. In use the Gemini's link
  carried ~11 writes/s while OGP asked for ~20 (both motors, one write
  each), so the queue grew for as long as the touch lasted. Paced motors
  therefore: compare in the toy's own steps (a level that lands on the step
  already sent is no write at all); a nonzero change of at most
  `wobble_band` of the range, from a nonzero step, waits until it has held
  `wobble_hold_ms` (a one-step wobble is mostly noise); and a toy's motors
  share one budget, a write every `toy_gap_ms` at most -- the motor written
  longest ago goes first, a jump before a wobble. A stop is never held
  by either, and a start from rest only by the toy's budget, so the edge
  latency stays as it was.

Pure Python: no asyncio, no I/O, no Qt. Single-threaded by contract — the
engine only touches it from its own event loop.
"""

import math
from typing import Dict, Optional, Sequence, Tuple

from haptic_actuators import compute_send_duration_ms

# (device_name, motor_idx); motor_idx -1 is the legacy device-wide slot.
FeatureKey = Tuple[str, int]


def level_step(value: float, steps: int) -> int:
    """The step the toy server makes of a 0-1 level -- buttplug's own
    `convert_to_step` (ceil), so any level above zero is at least step 1
    and the two never disagree about which step a level is."""
    if value <= 0.0:
        return 0
    return int(math.ceil(value * steps))


class FeatureSendGate:
    """Send bookkeeping + decision rules for one engine's features."""

    def __init__(self, default_interval_ms: float, *,
                 toy_gap_ms: float = 0.0, wobble_hold_ms: float = 0.0,
                 wobble_band: float = 0.0) -> None:
        self.default_interval_ms = float(default_interval_ms)
        # Paced motors (try_paced): the least time between two writes to one
        # toy, how long a small change must hold, and how small "small" is
        # (a fraction of the range; never less than one step).
        self.toy_gap_ms = float(toy_gap_ms)
        self.wobble_hold_ms = float(wobble_hold_ms)
        self.wobble_band = float(wobble_band)
        # Last value actually sent (0-1 level or stroke position).
        self.last_sent: Dict[FeatureKey, float] = {}
        # Last send time (ms, caller's clock — time.monotonic()*1000).
        self.last_send_ms: Dict[FeatureKey, float] = {}
        # "A fire-and-forget send is in flight" flags.
        self.inflight: Dict[FeatureKey, bool] = {}
        # Paced motors: their step count, the step they want and since when,
        # and each toy's last write (by device name).
        self.steps: Dict[FeatureKey, int] = {}
        self.wanted: Dict[FeatureKey, Tuple[int, float]] = {}
        self.last_toy_send_ms: Dict[str, float] = {}

    # ------------------------------------------------------------ decisions
    def can_send(self, key: FeatureKey, now_ms: float,
                 min_interval_ms: Optional[float] = None) -> bool:
        """True only when no send is in flight for this feature AND its rate
        cap has elapsed since the last send. Never blocks a first send."""
        if self.inflight.get(key):
            return False
        gap = (self.default_interval_ms if min_interval_ms is None
               else min_interval_ms)
        last = self.last_send_ms.get(key)
        return last is None or (now_ms - last) >= gap

    def try_continuous(self, key: FeatureKey, target: float,
                       now_ms: float) -> bool:
        """Grant a continuous-output send (vibrate/rotate/led/…) when the
        target changed since the last send and the feature is free. Records
        the send on grant. A never-sent feature counts as last-sent 0.0 —
        the server starts devices at rest, so commanding 0 again is noise."""
        if target == self.last_sent.get(key, 0.0):
            return False
        if not self.can_send(key, now_ms):
            return False
        self.last_sent[key] = target
        self.last_send_ms[key] = now_ms
        return True

    def try_linear(self, key: FeatureKey, position: float, now_ms: float,
                   min_interval_ms: float, min_delta: float,
                   duration_overlap: float,
                   max_interval_ms: float) -> Optional[int]:
        """Grant a linear (stroker) send: returns the commanded interpolation
        duration in ms, or None to hold this tick.

        Grants only when the feature is free at the linear cadence AND the
        position moved at least `min_delta` from the last *sent* position
        (a never-sent feature always passes — the resting seed must reach
        the device). The duration OVERSHOOTS the real gap since our last
        send (clamped, scaled by `duration_overlap`) so the device is still
        travelling when the next position lands — an undershoot is exactly
        what made slow motion "step". Self-adapts to the device's actual
        cadence (BLE jitter, in-flight stalls) because it is sized from the
        measured gap, not the nominal cap."""
        if not self.can_send(key, now_ms, min_interval_ms):
            return None
        last_pos = self.last_sent.get(key)
        if last_pos is not None and abs(position - last_pos) < min_delta:
            return None
        last_send = self.last_send_ms.get(key)
        interval = (now_ms - last_send if last_send is not None
                    else min_interval_ms)
        duration = compute_send_duration_ms(
            interval, duration_overlap, min_interval_ms, max_interval_ms)
        self.last_sent[key] = position
        self.last_send_ms[key] = now_ms
        return duration

    def is_pending(self, key: FeatureKey, target: float) -> bool:
        """True while a continuous feature's newest target hasn't been sent
        -- what try_continuous / try_paced hold back for the cap, the toy's
        budget, a wobble's hold or an in-flight send. The engine keeps
        passing while one is (a stop must still go out when nothing changes
        again); same never-sent-is-0.0 rule. A paced motor compares steps."""
        sent = self.last_sent.get(key, 0.0)
        steps = self.steps.get(key)
        if steps:
            return level_step(target, steps) != level_step(sent, steps)
        return target != sent

    # ------------------------------------------------------------ paced
    def _band(self, steps: int) -> int:
        """How many steps count as a wobble on a toy with `steps` steps."""
        if self.wobble_band <= 0.0:
            return 0
        return max(1, int(steps * self.wobble_band + 1e-9))

    def _note_want(self, key: FeatureKey, step: int, now_ms: float) -> float:
        """Remember the step this motor wants; returns since when."""
        held = self.wanted.get(key)
        if held is None or held[0] != step:
            self.wanted[key] = (step, now_ms)
            return now_ms
        return held[1]

    def paced_order(self, items: Sequence[tuple], now_ms: float) -> list:
        """A toy's paced motors in the order they may take its budget:
        stops first, then jumps before wobbles, then whichever was written
        longest ago -- so two motors that both keep changing take turns.
        Each item starts with (key, target, steps); the rest rides along."""
        def rank(item):
            key, target, steps = item[0], item[1], item[2]
            want = level_step(target, steps)
            sent = level_step(self.last_sent.get(key, 0.0), steps)
            self._note_want(key, want, now_ms)
            return (want != 0, abs(want - sent) <= self._band(steps),
                    self.last_send_ms.get(key, float("-inf")))
        return sorted(items, key=rank)

    def try_paced(self, key: FeatureKey, target: float, steps: int,
                  now_ms: float) -> bool:
        """Grant a send to a motor of a toy on a link that can't take
        everything (see the module docstring). Records the send, and the
        toy's budget, on grant."""
        self.steps[key] = steps
        want = level_step(target, steps)
        sent = level_step(self.last_sent.get(key, 0.0), steps)
        since = self._note_want(key, want, now_ms)
        if want == sent:
            return False                    # the toy is on that step already
        if not self.can_send(key, now_ms):
            return False
        if want != 0:                       # a stop is never held back
            if (sent != 0 and abs(want - sent) <= self._band(steps)
                    and now_ms - since < self.wobble_hold_ms):
                return False                # a wobble: wait until it holds
            last_toy = self.last_toy_send_ms.get(key[0])
            if last_toy is not None and now_ms - last_toy < self.toy_gap_ms:
                return False                # the toy's link is busy
        self.last_sent[key] = target
        self.last_send_ms[key] = now_ms
        self.last_toy_send_ms[key[0]] = now_ms
        return True

    # ------------------------------------------------------------ in-flight
    def set_inflight(self, key: FeatureKey, flag: bool) -> None:
        self.inflight[key] = bool(flag)

    # ------------------------------------------------------------ lifecycle
    def clear(self) -> None:
        """Forget everything — used on (re)connect and disconnect. The server
        stops devices when a session ends, so a routed target unchanged
        across the outage must be re-sent: keeping the old `last_sent` cache
        would leave the change gate suppressing it and the toy silent until
        the value next moved."""
        self.last_sent.clear()
        self.last_send_ms.clear()
        self.inflight.clear()
        self.steps.clear()
        self.wanted.clear()
        self.last_toy_send_ms.clear()

    def forget_device(self, device_name: str) -> None:
        """Drop all state for one device (unplugged / powered off) so a key
        reused by a later reconnect starts from a clean slate."""
        for d in (self.last_sent, self.last_send_ms, self.inflight,
                  self.steps, self.wanted):
            for k in [k for k in d if k[0] == device_name]:
                d.pop(k, None)
        self.last_toy_send_ms.pop(device_name, None)
