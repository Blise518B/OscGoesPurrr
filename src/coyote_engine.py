# coyote_engine.py
# Sealed DG-Lab Coyote 3.0 engine: up to two of them (coyote_limits.SLOTS),
# straight over Bluetooth -- no DG-Lab app in between. Outside callers use
# the public methods only; the Bluetooth detail stays in coyote_ble.py and
# the byte layout in coyote_protocol.py.
#
# It is e-stim, so this is the last gate before a pulse reaches a person
# and its rules hold whatever the caller does:
#
#   * **The strength is the device's.** Each channel's strength lives in the
#     Coyote and its wheel changes it; the engine reads it from the device's
#     answers (B1) and never raises it by itself. Contacts only ever move
#     the pulse intensity *inside* that strength (0-100 %), so a touch can
#     never play harder than the wheel -- or the page's own strength slider,
#     which asks the device and climbs a few steps a frame -- was set to.
#   * **Nothing is assumed about the strength.** What the engine knows is
#     what the device said. A change the device doesn't answer is asked
#     again, never taken as done.
#   * **Every connection starts at zero.** Until the device has *said* a
#     channel's strength is 0, that channel plays nothing and nothing else
#     is asked of it -- however long the answer takes. What the page asks
#     meanwhile (a strength, Feel it) is refused, not kept for later:
#     nothing fires by itself minutes after it was pressed.
#   * **The soft limit is written first** (BF, before any output frame): it
#     caps the wheel too, and a connection whose limit couldn't be written
#     is dropped. The engine caps what it asks for to it as well, and brings
#     a strength down that a lowered limit left above it.
#   * **Rising is slow, falling is at once.** A channel's output climbs to
#     full over its rise time and drops in the next 25 ms.
#   * **A level nobody sends again plays nothing** (LEVEL_TTL_S): the router
#     sends every tick, so a stalled one goes quiet by itself.
#   * **Paused** (Stop, Home's switch to Off) silences both channels, forces
#     the strength to 0 -- and back to 0 if the wheel is turned meanwhile --
#     and refuses everything until it is switched on; the facade keeps it
#     across restarts.
#   * Letting go of a device -- release, stop, a slot given another device,
#     a lost link, the app closing -- sets its strength to 0 first, twice,
#     every device at once and none waiting for another; no write and no
#     disconnect is waited for longer than its own short limit.
#   * **A Coyote is only ever one the user picked.** A slot holds a
#     Bluetooth address the caller gave it; the engine connects to those and
#     no other, however near another Coyote is.
#
# Threads: one asyncio loop on its own thread runs everything Bluetooth
# (scan, connect, writes, the device's answers). A second small thread keeps
# the 100 ms beat with time.sleep, which Windows keeps to the millisecond
# (asyncio's own timeouts round up to the 15.6 ms clock step, see
# precise_alarm.py) -- the device plays 100 ms per frame, so a late frame is
# a gap. The router calls set_levels() from its thread; that only stores two
# numbers. The device is written every 100 ms because that is its protocol,
# not sooner on a change: each frame *is* the next 100 ms of output.

import asyncio
import math
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import coyote_limits as limits
import coyote_protocol as proto
from coyote_limits import CHANNELS, SLOTS

_SCAN_S = 4.0
# Looking again for a slot's device that isn't there: every few seconds at
# first, then rarely -- a scan shares the radio with every connected device.
_RESCAN_S = (3.0, 6.0, 12.0, 30.0)
_BATTERY_EVERY_S = 60.0
# No await on a device is open-ended: a write on the beat, the limit at
# connect, the goodbye's writes and its pause for them to leave, the
# disconnect. stop() waits for the goodbye (two writes, then the close).
_WRITE_S = 1.0
_GOODBYE_WRITE_S = 0.3
_GOODBYE_SETTLE_S = 0.1
_CLOSE_S = 1.0
_BATTERY_S = 2.0
_STOP_WAIT_S = 2.5
_NEVER = -1e18


def _cancelled() -> bool:
    """Whether the running task itself is being cancelled (the engine
    stopping, a writer let go). bleak's Windows backend also raises
    CancelledError when *Windows* gives up on an operation; that one is a
    failed operation like any other and must not end the supervisor or
    skip a goodbye. Before Python 3.11 the two can't be told apart, and
    every one counts as ours."""
    task = asyncio.current_task()
    cancelling = getattr(task, "cancelling", None)
    return True if cancelling is None else cancelling() > 0


def _unit(value) -> float:
    """A level as 0..1; anything that isn't a finite number is 0."""
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(f):
        return 0.0
    return max(0.0, min(1.0, f))


class _Channel:
    def __init__(self) -> None:
        # set from outside, under the engine's lock
        self.level = 0.0
        self.level_at = _NEVER
        self.test_until = _NEVER
        self.want: Optional[int] = None         # the strength the page asked for
        self.limit = limits.default("limit")
        self.period = proto.period_byte(proto.period_from_hz(limits.default("hz")))
        self.rise_s = limits.default("rise_s")
        self.frequency_balance = limits.default("frequency_balance")
        self.intensity_balance = limits.default("intensity_balance")
        # the loop's own
        self.out = 0.0                          # the intensity last sent, 0..100
        self.reported: Optional[int] = None     # the strength the device said
        self.asked: Optional[int] = None        # what the change in flight set
        self.must_zero = True                   # until the device says 0

    def quiet(self) -> None:
        """No level, no Feel it."""
        self.level = 0.0
        self.level_at = _NEVER
        self.test_until = _NEVER

    def reset(self) -> None:
        """A new connection: nothing known, nothing wanted, zero first."""
        self.quiet()
        self.want = None
        self.out = 0.0
        self.reported = None
        self.asked = None
        self.must_zero = True


class _Slot:
    def __init__(self, index: int) -> None:
        self.index = index
        self.address = ""
        self.channels: Dict[str, _Channel] = {c: _Channel() for c in CHANNELS}
        self.link = None
        self.name = ""
        self.battery: Optional[int] = None
        self.feedback = False       # the device has answered since it connected
        self.unanswered = 0
        self.seq = 0
        self.waiting: Optional[int] = None
        self.wait_until = 0.0
        self.bf_due = False
        self.stale = False
        self.token: Optional[object] = None     # this connection, among earlier ones
        self.wake: Optional[asyncio.Event] = None
        self.task: Optional[asyncio.Task] = None


class CoyoteEngine:
    """Sealed: primitive public methods, all state private. Threadsafe."""

    def __init__(self, radio_factory: Optional[Callable[[], Any]] = None,
                 clock: Callable[[], float] = time.monotonic,
                 log: Optional[Callable[[str], None]] = None,
                 beat: bool = True):
        if radio_factory is None:
            import coyote_ble
            radio_factory = coyote_ble.BleakRadio
        self._radio = radio_factory()
        self._clock = clock
        self._log = log or (lambda _m: None)
        self._beat = bool(beat)
        self._state_callback: Callable[[], None] = lambda: None

        self._lock = threading.RLock()
        self._slots: List[_Slot] = [_Slot(i) for i in range(SLOTS)]

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._beat_thread: Optional[threading.Thread] = None
        self._beat_stop = threading.Event()
        self._linked = threading.Event()
        self._scan_now: Optional[asyncio.Event] = None
        self._goodbyes: Set[asyncio.Task] = set()

        self._want = False
        self._look = False          # one scan asked for, slots missing or not
        self._paused = False
        self._scanning = False
        self._last_error = ""
        self._seen: List[Dict[str, Any]] = []
        self._snapshot: List[Dict[str, Any]] = self._build_snapshot()

    # ---- status -------------------------------------------------------
    @property
    def is_available(self) -> bool:
        return bool(getattr(self._radio, "available", True))

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return any(s["connected"] for s in self._snapshot)

    @property
    def is_paused(self) -> bool:
        return self._paused

    def connected_slots(self) -> Set[int]:
        with self._lock:
            return {s["slot"] for s in self._snapshot if s["connected"]}

    def status_snapshot(self) -> Dict[str, Any]:
        """`seen` is every Coyote of the last scan -- address, name, signal
        (rssi) and the slot it is in, None for one nobody picked."""
        with self._lock:
            slots = [dict(s, channels={c: dict(v) for c, v in s["channels"].items()})
                     for s in self._snapshot]
            by_address = {s.address: s.index for s in self._slots if s.address}
            seen = [dict(d, slot=by_address.get(d["address"])) for d in self._seen]
        error = self._last_error
        if not self.is_available:
            error = getattr(self._radio, "unavailable_reason", "") or "Bluetooth unavailable"
        return {
            "available": self.is_available,
            "wanted": self._want,
            "paused": self._paused,
            "scanning": self._scanning,
            "error": error,
            "slots": slots,
            "seen": seen,
        }

    def live(self) -> List[Dict[str, Dict[str, float]]]:
        """Per slot, per channel: the level asked for and the intensity
        going out right now (0..100). For the page's meters."""
        now = self._clock()
        with self._lock:
            return [{name: {"level": self._target(ch, now) / 100.0 if s.link else 0.0,
                            "out": float(ch.out) if s.link else 0.0,
                            "testing": bool(s.link and now < ch.test_until)}
                     for name, ch in s.channels.items()} for s in self._slots]

    def set_state_callback(self, fn: Optional[Callable[[], None]]) -> None:
        """Called when a device comes or goes, its strength or battery
        changes, a scan starts or ends, or a setting lands -- from the loop
        thread or the caller's. Must be cheap and thread-safe."""
        self._state_callback = fn or (lambda: None)

    # ---- settings (cold path) -----------------------------------------
    def configure(self, slots: List[Dict[str, Any]]) -> None:
        """What each slot is set to: `{"address": str, "channels": {"A":
        {limit, hz, rise_s, frequency_balance, intensity_balance}, "B":
        {...}}}`. The address is the one Coyote the slot may connect to
        ("" = none). Every value is brought inside coyote_limits' ranges
        here, whatever the caller holds. A changed limit or balance is
        written to the device before its next frame; a slot given another
        address lets go of the device it had."""
        dropped = []
        with self._lock:
            for slot in self._slots:
                cfg = slots[slot.index] if slot.index < len(slots) else {}
                cfg = cfg if isinstance(cfg, dict) else {}
                address = cfg.get("address")
                address = address.strip() if isinstance(address, str) else ""
                if address != slot.address:
                    slot.address = address
                    if slot.link is not None and getattr(slot.link, "address", "") != address:
                        dropped.append(slot.index)
                chans = cfg.get("channels") if isinstance(cfg.get("channels"), dict) else {}
                for name, ch in slot.channels.items():
                    c = chans.get(name) if isinstance(chans.get(name), dict) else {}
                    before = (ch.limit, ch.frequency_balance, ch.intensity_balance)
                    ch.limit = limits.clean("limit", c.get("limit"))
                    ch.frequency_balance = limits.clean(
                        "frequency_balance", c.get("frequency_balance"))
                    ch.intensity_balance = limits.clean(
                        "intensity_balance", c.get("intensity_balance"))
                    ch.period = proto.period_byte(
                        proto.period_from_hz(limits.clean("hz", c.get("hz"))))
                    ch.rise_s = limits.clean("rise_s", c.get("rise_s"))
                    if before != (ch.limit, ch.frequency_balance, ch.intensity_balance):
                        slot.bf_due = True
        for index in dropped:
            self._run_soon(lambda i=index: self._drop(i, "given another device"))
        self._publish()

    # ---- hot path (router thread) --------------------------------------
    def set_levels(self, slot: int, level_a, level_b) -> None:
        """The newest 0..1 level for a slot's two channels. The router calls
        it every tick, zeros too: a level not sent again for LEVEL_TTL_S
        plays nothing."""
        if not 0 <= slot < SLOTS:
            return
        now = self._clock()
        with self._lock:
            if self._paused:
                return
            s = self._slots[slot]
            for name, level in (("A", level_a), ("B", level_b)):
                ch = s.channels[name]
                ch.level = _unit(level)
                ch.level_at = now

    # ---- the page -------------------------------------------------------
    def set_strength(self, slot: int, channel: str, value) -> bool:
        """Ask the device for a channel strength (0..its soft limit). Going
        up climbs a few steps per answered frame; the wheel, turned
        meanwhile, wins. False -- and forgotten -- while paused, not
        connected, or before the device has said its strength is 0."""
        if not 0 <= slot < SLOTS or channel not in CHANNELS:
            return False
        try:
            value = float(value)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(value):
            return False
        with self._lock:
            s = self._slots[slot]
            ch = s.channels[channel]
            if self._paused or s.link is None or ch.must_zero or ch.reported is None:
                return False
            ch.want = max(0, min(ch.limit, limits.ABS_MAX_STRENGTH, int(round(value))))
        return True

    def test(self, slot: int, channel: str, on: bool) -> bool:
        """Feel it: play the channel at full intensity -- at the strength
        the device is set to -- until switched off, TEST_MAX_S at most.
        False while paused, not connected, or before the device has said
        its strength is 0 (it would otherwise start by itself, later)."""
        if not 0 <= slot < SLOTS or channel not in CHANNELS:
            return False
        now = self._clock()
        with self._lock:
            s = self._slots[slot]
            ch = s.channels[channel]
            if not on:
                ch.test_until = _NEVER
                return True
            if self._paused or s.link is None or ch.must_zero or ch.reported is None:
                return False
            ch.test_until = now + limits.TEST_MAX_S
        return True

    def end_all(self) -> None:
        """Both channels of every slot silent in the next frame, sent now,
        and Feel it ended (Off, VRChat gone quiet, the feature off). The
        strength stays where the wheel put it."""
        with self._lock:
            for s in self._slots:
                for ch in s.channels.values():
                    ch.quiet()
        self._call_soon(self._tick)

    def set_paused(self, paused: bool) -> None:
        """Stop: silent now, every strength forced back to 0 -- whatever the
        engine believed it was, and again if the wheel is turned while
        stopped -- and nothing new (levels, Feel it, the strength slider)
        until it is switched on. Switched on, the strength is still 0."""
        with self._lock:
            self._paused = bool(paused)
            if paused:
                for s in self._slots:
                    for ch in s.channels.values():
                        ch.quiet()
                        ch.want = None
                        ch.must_zero = True
        if paused:
            self._call_soon(self._tick)
        self._publish()

    # ---- lifecycle (cold path) -------------------------------------------
    def start(self, auto_connect: bool) -> None:
        """Start the Bluetooth thread. With auto_connect it looks for the
        slots' own devices straight away and keeps them connected."""
        self._want = bool(auto_connect)
        if self._thread is not None and self._thread.is_alive():
            self._kick_scan()
            return
        loop = asyncio.new_event_loop()
        ready = threading.Event()
        self._loop = loop
        self._thread = threading.Thread(target=self._thread_main, args=(loop, ready),
                                        daemon=True, name="CoyoteBLE")
        self._thread.start()
        ready.wait(2.0)
        if self._beat:
            self._beat_stop = threading.Event()
            self._beat_thread = threading.Thread(
                target=self._beat_main, args=(self._beat_stop,),
                daemon=True, name="CoyoteBeat")
            self._beat_thread.start()

    def stop(self) -> None:
        """Every device to zero and let go, both threads ended."""
        self._want = False
        self._look = False
        self._beat_stop.set()
        loop, thread = self._loop, self._thread
        if loop is None or thread is None:
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(self._drop_all("closed"), loop)
            fut.result(timeout=_STOP_WAIT_S)
        except Exception:  # noqa: BLE001 -- best effort; the thread ends below
            pass
        try:
            loop.call_soon_threadsafe(loop.stop)
        except RuntimeError:
            pass
        thread.join(timeout=_STOP_WAIT_S)
        beat = self._beat_thread
        if beat is not None:
            beat.join(timeout=1.0)
        self._loop = None
        self._thread = None
        self._beat_thread = None
        self._publish()

    def connect(self) -> None:
        """Look for Coyotes now and keep the slots' own connected. One that
        no slot holds is only listed (status_snapshot's `seen`): it is the
        caller's to put in a slot, never the engine's."""
        self._want = True
        self._look = True
        self._last_error = ""
        if self._thread is None or not self._thread.is_alive():
            self.start(True)
        else:
            self._kick_scan()

    def release(self) -> None:
        """Let go of every device (strength to zero first) and stop
        reconnecting, so the DG-Lab app can have them."""
        self._want = False
        self._look = False
        self._run_soon(lambda: self._drop_all("let go"))

    def tick(self) -> None:
        """One beat, for a caller that keeps its own (tests)."""
        self._call_soon(self._tick)

    # ---- the beat --------------------------------------------------------
    def _beat_main(self, stop: threading.Event) -> None:
        next_at = time.perf_counter()
        while not stop.is_set():
            if not self._linked.wait(0.5):
                next_at = time.perf_counter()       # nothing connected: no beat
                continue
            next_at += proto.FRAME_S
            delay = next_at - time.perf_counter()
            if delay < -proto.FRAME_S:
                next_at = time.perf_counter()       # the PC slept: start anew
            elif delay > 0:
                time.sleep(delay)
            self._call_soon(self._tick)

    def _tick(self) -> None:
        for slot in self._slots:
            if slot.link is not None and slot.wake is not None:
                slot.wake.set()

    # ---- loop thread -----------------------------------------------------
    def _thread_main(self, loop: asyncio.AbstractEventLoop, ready: threading.Event) -> None:
        asyncio.set_event_loop(loop)
        self._scan_now = asyncio.Event()
        for slot in self._slots:
            slot.wake = asyncio.Event()
        loop.create_task(self._supervise())
        ready.set()
        try:
            loop.run_forever()
        finally:
            tasks = asyncio.all_tasks(loop)
            for t in tasks:
                t.cancel()
            loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    def _call_soon(self, fn, *args) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:
            pass  # loop closing

    def _run_soon(self, coro_fn) -> None:
        """Schedule a coroutine on the loop without waiting. It is only
        created once the loop is known to be up, so a stopped engine never
        leaves one un-awaited."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(lambda: loop.create_task(coro_fn()))
        except RuntimeError:
            pass

    def _kick_scan(self) -> None:
        def _set():
            if self._scan_now is not None:
                self._scan_now.set()
        self._call_soon(_set)

    def _missing(self) -> bool:
        return any(s.address and s.link is None for s in self._slots)

    async def _supervise(self) -> None:
        battery_due = 0.0
        gap = 0
        while True:
            try:
                if self._want and self.is_available and (self._look or self._missing()):
                    opened = await self._scan_and_open()
                    gap = 0 if opened else min(gap + 1, len(_RESCAN_S) - 1)
                now = self._clock()
                if now >= battery_due and any(s.link is not None for s in self._slots):
                    battery_due = now + _BATTERY_EVERY_S
                    await self._read_batteries()
            except BaseException as e:  # noqa: BLE001 -- the supervisor never dies
                if _cancelled() or not isinstance(e, (Exception, asyncio.CancelledError)):
                    raise
                self._scanning = False
                self._last_error = f"Coyote: Bluetooth gave up ({e!r})"
                self._log(self._last_error)
                self._publish()
            try:
                await asyncio.wait_for(self._scan_now.wait(), _RESCAN_S[gap])
                self._scan_now.clear()
                gap = 0
            except asyncio.TimeoutError:
                pass

    async def _scan_and_open(self) -> int:
        """One scan; connect every found Coyote a slot holds. Returns how
        many it connected."""
        self._look = False
        self._scanning = True
        self._publish()
        with self._lock:
            # the slots' own are found by address too: a Coyote may leave
            # its name out (coyote_ble.is_coyote)
            known = [s.address for s in self._slots if s.address]
        try:
            found = await self._radio.discover(_SCAN_S, known)
        except (Exception, asyncio.CancelledError) as e:  # noqa: BLE001
            if _cancelled():
                raise
            self._last_error = f"Bluetooth scan failed: {e or type(e).__name__}"
            found = []
        finally:
            self._scanning = False
        found = sorted(found, key=lambda f: (-(f.rssi if f.rssi is not None else -999),
                                             f.address))
        with self._lock:
            self._seen = [{"address": f.address, "name": f.name, "rssi": f.rssi}
                          for f in found]
        opened = 0
        for item in found:
            if not self._want:
                break
            slot = next((s for s in self._slots if s.address == item.address), None)
            if slot is None or slot.link is not None:
                continue            # nobody's, or already here
            if await self._open(slot, item):
                opened += 1
        if not found and self._want and not any(s.link is not None for s in self._slots):
            self._last_error = ("No Coyote found. Is it on, and the DG-Lab app closed "
                                "or disconnected? " + proto.HIDDEN_NAME_HINT)
        self._publish()
        return opened

    async def _open(self, slot: _Slot, item) -> bool:
        index = slot.index
        # This connection's own mark: a callback of an earlier link to the
        # same device (its disconnect can arrive seconds late) is not ours.
        token = object()
        try:
            link = await self._radio.open(
                item,
                lambda: self._call_soon(self._lost, index, token, "disconnected"),
                lambda data: self._call_soon(self._heard, index, token, data))
        except (Exception, asyncio.CancelledError) as e:  # noqa: BLE001
            if _cancelled():
                raise
            self._last_error = f"Coyote {index + 1}: {e or type(e).__name__}"
            self._log(f"Coyote {index + 1}: couldn't connect ({e or type(e).__name__})")
            return False
        installed = False
        try:
            with self._lock:
                # Let go, stopped, or the slot emptied or given another
                # device while the radio was connecting: this Coyote is no
                # longer one the user picked, so nothing is written to it
                # -- its limit, which it would keep, least of all.
                still = (self._want and slot.link is None
                         and slot.address == item.address)
            if not still:
                return False
            # The limit first: no output frame ever goes to a device whose
            # ceiling couldn't be set.
            written = self._bf(slot)
            try:
                await asyncio.wait_for(link.write(written), _WRITE_S)
            except (Exception, asyncio.CancelledError) as e:  # noqa: BLE001
                if _cancelled():
                    raise
                self._last_error = (f"Coyote {index + 1}: its limit couldn't be set "
                                    f"({e or type(e).__name__})")
                self._log(self._last_error)
                return False
            with self._lock:
                # Everything may have changed while the radio was busy:
                # released, stopped, the slot emptied or given another device.
                if (self._want and slot.link is None
                        and slot.address == item.address):
                    for ch in slot.channels.values():
                        ch.reset()
                    slot.link = link
                    slot.token = token
                    slot.name = item.name
                    slot.battery = None
                    slot.feedback = False
                    slot.unanswered = 0
                    slot.waiting = None
                    # a limit changed during that write goes out before the
                    # first frame
                    slot.bf_due = self._bf(slot) != written
                    installed = True
            if not installed:
                return False
        finally:
            if not installed:
                await self._close(link)
        self._linked.set()
        slot.task = asyncio.get_running_loop().create_task(self._writer(slot, link, token))
        slot.wake.set()             # the first frame, now: silent, strength to 0
        self._last_error = ""
        self._log(f"Coyote {index + 1}: connected")
        self._publish()
        try:
            slot.battery = await asyncio.wait_for(link.read_battery(), _BATTERY_S)
        except (Exception, asyncio.CancelledError):  # noqa: BLE001
            if _cancelled():
                raise
            slot.battery = None
        return True

    def _bf(self, slot: _Slot) -> bytes:
        with self._lock:
            a, b = slot.channels["A"], slot.channels["B"]
            return proto.encode_bf(a.limit, b.limit,
                                   a.frequency_balance, b.frequency_balance,
                                   a.intensity_balance, b.intensity_balance)

    async def _read_batteries(self) -> None:
        changed = False
        for slot in self._slots:
            link = slot.link
            if link is None:
                continue
            try:
                level = await asyncio.wait_for(link.read_battery(), _BATTERY_S)
            except (Exception, asyncio.CancelledError):  # noqa: BLE001
                if _cancelled():
                    raise
                continue
            if level != slot.battery:
                slot.battery = level
                changed = True
        if changed:
            self._publish()

    # ---- frames ----------------------------------------------------------
    def _target(self, ch: _Channel, now: float) -> float:
        """The intensity (0..100) a channel should be at. Lock held."""
        if self._paused or ch.must_zero or ch.reported is None:
            return 0.0
        if now < ch.test_until:
            return 100.0
        if now - ch.level_at > limits.LEVEL_TTL_S:
            return 0.0
        return _unit(ch.level) * 100.0

    def _strength_step(self, slot: _Slot, now: float) -> Tuple[int, Dict[str, int], Dict[str, int]]:
        """This frame's sequence number, modes and settings. Lock held.

        One change at a time: while one waits for the device's answer the
        frame leaves the strength alone. An answer that never comes changes
        nothing the engine knows -- what the device last said stands -- and
        the change is asked again (an absolute setting, so twice is once)."""
        modes = {c: proto.MODE_KEEP for c in CHANNELS}
        sets = {c: 0 for c in CHANNELS}
        if slot.waiting is not None:
            if now < slot.wait_until:
                return 0, modes, sets
            slot.waiting = None
            slot.unanswered += 1
            if slot.unanswered == 1:
                slot.stale = True           # the snapshot: publish after the write
            for ch in slot.channels.values():
                ch.asked = None
        changing = False
        for name, ch in slot.channels.items():
            if ch.must_zero:
                step = 0
            else:
                cur = ch.reported
                if cur is None:
                    continue                # can't be: zeroing ends on an answer
                want = ch.want
                if want is None:
                    if cur <= ch.limit:
                        continue
                    want = ch.limit         # the limit was lowered under it
                want = max(0, min(want, ch.limit))
                if want == cur:
                    if ch.want is not None:
                        ch.want = None
                        slot.stale = True
                    continue
                step = want if want < cur else min(want, cur + limits.STRENGTH_STEP_UP)
            modes[name] = proto.MODE_SET
            sets[name] = step
            ch.asked = step
            changing = True
        if not changing:
            return 0, modes, sets
        slot.seq = slot.seq % 15 + 1            # 1..15, never 0
        slot.waiting = slot.seq
        slot.wait_until = now + limits.ACK_WAIT_S
        return slot.seq, modes, sets

    def _frame_for(self, slot: _Slot, now: float) -> bytes:
        with self._lock:
            seq, modes, sets = self._strength_step(slot, now)
            periods: Dict[str, int] = {}
            intensities: Dict[str, List[int]] = {}
            for name, ch in slot.channels.items():
                target = self._target(ch, now)
                step = 100.0 * proto.SLICE_S / max(0.05, ch.rise_s)
                out = ch.out
                vals = []
                for _ in range(proto.SLICES):
                    out = target if target <= out else min(target, out + step)
                    vals.append(int(round(out)))
                ch.out = out
                periods[name] = ch.period
                intensities[name] = vals
        return proto.encode_b0(seq, modes["A"], modes["B"], sets["A"], sets["B"],
                               periods["A"], intensities["A"],
                               periods["B"], intensities["B"])

    async def _writer(self, slot: _Slot, link, token) -> None:
        while True:
            await slot.wake.wait()
            slot.wake.clear()
            try:
                if slot.bf_due:
                    slot.bf_due = False
                    await asyncio.wait_for(link.write(self._bf(slot)), _WRITE_S)
                await asyncio.wait_for(
                    link.write(self._frame_for(slot, self._clock())), _WRITE_S)
            except (Exception, asyncio.CancelledError) as e:  # noqa: BLE001
                if _cancelled():
                    raise
                self._lost(slot.index, token, f"write failed: {e or type(e).__name__}")
                return
            if slot.stale:
                slot.stale = False
                self._publish()

    def _heard(self, index: int, token, data: bytes) -> None:
        """The device's answer (loop thread)."""
        parsed = proto.decode_b1(data)
        slot = self._slots[index]
        if parsed is None or slot.link is None or slot.token is not token:
            return
        seq, a, b = parsed
        with self._lock:
            ours = slot.waiting is not None and seq == slot.waiting
            changed = not slot.feedback
            slot.feedback = True
            for ch, value in ((slot.channels["A"], a), (slot.channels["B"], b)):
                if ch.reported != value:
                    changed = True
                    if seq == 0:
                        ch.want = None      # the wheel was turned: it wins
                if ours and ch.asked is not None and value != ch.asked:
                    ch.want = None          # the device's own limit said no
                ch.reported = value
                if value == 0:
                    changed = changed or ch.must_zero
                    ch.must_zero = False
                elif self._paused:
                    ch.must_zero = True     # stopped: back to 0, wheel or not
            if ours:
                slot.waiting = None
                for ch in slot.channels.values():
                    ch.asked = None
        if changed or ours:
            self._publish()

    # ---- letting go ------------------------------------------------------
    async def _farewell(self, link) -> None:
        """Strength to zero and silent, twice, each given a moment to leave
        the radio before the link closes behind it (best effort, bounded)."""
        for seq in (1, 2):
            try:
                await asyncio.wait_for(
                    link.write(proto.silent_b0(seq, proto.MODE_SET, proto.MODE_SET, 0, 0)),
                    _GOODBYE_WRITE_S)
            except (Exception, asyncio.CancelledError):  # noqa: BLE001
                if _cancelled():
                    raise
                return
            await asyncio.sleep(_GOODBYE_SETTLE_S)

    async def _close(self, link) -> None:
        try:
            await asyncio.wait_for(link.close(), _CLOSE_S)
        except (Exception, asyncio.CancelledError):  # noqa: BLE001
            if _cancelled():
                raise
            # already gone, or it hangs: let it be

    async def _goodbye(self, link) -> None:
        await self._farewell(link)
        await self._close(link)

    def _say_goodbye(self, link) -> None:
        """A goodbye on its own task, kept track of so stop() can wait for
        it: quitting right after Forget still zeroes that Coyote."""
        loop = self._loop
        if loop is None or link is None:
            return
        task = loop.create_task(self._goodbye(link))
        self._goodbyes.add(task)
        task.add_done_callback(self._goodbyes.discard)

    def _detach(self, index: int):
        """Take a slot's link out of the engine (its writer ended); the
        caller says goodbye to it and closes it. None if it had none."""
        slot = self._slots[index]
        link, task = slot.link, slot.task
        if link is None:
            return None
        with self._lock:
            slot.link = None
            slot.task = None
            slot.token = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        return link

    async def _drop(self, index: int, reason: str) -> None:
        link = self._detach(index)
        if link is None:
            return
        self._after_change()
        self._log(f"Coyote {index + 1}: {reason}")
        self._say_goodbye(link)

    async def _drop_all(self, reason: str) -> None:
        """Every device to zero at once, then every disconnect at once: no
        Coyote waits for another's write or close, none of them longer than
        its own limit, and one that fails takes nothing from the others.
        Goodbyes already under way (a slot just emptied, a link just lost)
        are waited for too."""
        links = [(slot.index, self._detach(slot.index)) for slot in self._slots]
        links = [(i, link) for i, link in links if link is not None]
        self._after_change()
        for i, _link in links:
            self._log(f"Coyote {i + 1}: {reason}")
        await asyncio.gather(*(self._farewell(link) for _i, link in links),
                             return_exceptions=True)
        await asyncio.gather(*(self._close(link) for _i, link in links),
                             *list(self._goodbyes), return_exceptions=True)

    def _lost(self, index: int, token, reason: str) -> None:
        slot = self._slots[index]
        if slot.link is None or slot.token is not token:
            return                  # a link already replaced or let go
        link = self._detach(index)
        self._last_error = f"Coyote {index + 1} {reason}"
        self._log(self._last_error)
        # still try to leave it at zero: a failed write isn't a dead link
        self._say_goodbye(link)
        self._after_change()
        self._kick_scan()

    def _after_change(self) -> None:
        if not any(s.link is not None for s in self._slots):
            self._linked.clear()
        self._publish()

    def _build_snapshot(self) -> List[Dict[str, Any]]:
        return [{
            "slot": s.index,
            "address": s.address,
            "name": s.name if s.link is not None else "",
            "connected": s.link is not None,
            "battery": s.battery if s.link is not None else None,
            "feedback": bool(s.link is not None and s.feedback),
            "unanswered": s.unanswered,
            "channels": {name: {
                "strength": ch.reported if s.link is not None else None,
                "want": ch.want,
                "limit": ch.limit,
                "zeroing": bool(s.link is not None and ch.must_zero),
            } for name, ch in s.channels.items()},
        } for s in self._slots]

    def _publish(self) -> None:
        with self._lock:
            self._snapshot = self._build_snapshot()
        try:
            self._state_callback()
        except Exception:  # noqa: BLE001
            pass
