"""Standalone Bluetooth probe for the DG-Lab Coyote 3.0.

Run this before trusting src/coyote_engine.py on a body: it finds the
Coyote, checks what the engine assumes about it one question at a time, and
writes down what the device really did. No UI and no app state -- just
`bleak` and the app's own frame encoder (src/coyote_protocol.py), so what
is tested here is what OGP sends.

    python tools/coyote_probe.py scan [--seconds 8]
    python tools/coyote_probe.py bench [address]        <- the guided run
    python tools/coyote_probe.py gatt [address]
    python tools/coyote_probe.py listen [address] [--seconds 20]
    python tools/coyote_probe.py query [address]
    python tools/coyote_probe.py zero [address]
    python tools/coyote_probe.py limit [address] --a 20 --b 20
    python tools/coyote_probe.py pulse [address] --channel A --strength 5 [--seconds 2] [--hz 100]
    python tools/coyote_probe.py deadman [address] --channel A --strength 5
    python tools/coyote_probe.py drop [address] --channel A --strength 5
    python tools/coyote_probe.py timing [address] [--frames 100]

Without an address the nearest Coyote found is used (it advertises as
"47L121000") -- so with somebody else's Coyote in the room, give yours.
Close the DG-Lab app first, or disconnect it there: a Coyote takes one
Bluetooth connection.

What each one answers:
  scan     is it there, and how strong is its signal
  gatt     does it have the services the protocol document names
  listen   does turning a wheel send a report (B1 with sequence 0)? Nothing
           is changed: silent frames only.
  query    does a frame that changes nothing, but carries a sequence number,
           get the current strength back? (If so, the engine can read the
           strength at connect instead of only zeroing it.)
  zero     does setting 0 get answered, also when it already was 0? (The
           engine plays nothing until the device has said 0.)
  limit    writes a soft limit (0-200) and, for one under 30, asks for more
           than it: does the device hold the line? THE DEVICE KEEPS WHAT
           THIS WRITES, across power cycles, for the DG-Lab app too -- the
           limits you give and the balance values (--frequency-balance 160
           --intensity-balance 0 are the DG-Lab defaults). Nothing else
           here writes them, and the protocol has no way to read them
           first: note yours in the DG-Lab app before, and use this
           command to put them back.
  pulse    plays one channel: strength up, intensity ramps in over a
           second, holds, off, strength back to 0. THIS IS FELT.
  deadman  plays, then stops sending while staying connected, and asks you
           what happened: the engine counts on the output ending by itself.
  drop     plays, then cuts the Bluetooth link with no goodbye -- what a
           crash of the app or the PC does -- asks what happened, and
           reconnects to read the strength the Coyote was left at.
  timing   how regular the 100 ms beat arrives at the radio

Rules it keeps whatever is asked:
  * anything that is felt asks first, every time, and takes only a typed
    "yes";
  * before it plays, the device has to have *said* its strength is 0, and
    then that it is exactly the strength asked for -- no answer, or another
    number, and nothing plays;
  * strength never past 30 here, also when testing a limit, and it stops
    playing the moment the device reports more (a wheel turned up);
  * a pulse never longer than 10 s;
  * every command ends by setting both strengths to 0 twice -- an error or
    Ctrl+C included -- and says so only if the writes went out.
Put the pads somewhere below the waist; never so the current crosses the
chest. The wheel is yours throughout: turning it down always works.

Each run is saved as JSON under %LOCALAPPDATA%\\OscGoesPurrr\\coyote_probe\\.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

try:
    from bleak import BleakClient, BleakScanner
except ImportError:
    print("This probe needs the 'bleak' package (pip install bleak).")
    sys.exit(2)

import coyote_protocol as proto  # noqa: E402

MAX_STRENGTH = 30           # this probe's own ceiling
MAX_SECONDS = 10.0
ANSWER_WAIT_S = 1.0
OUT_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "OscGoesPurrr" / "coyote_probe"


class Abort(Exception):
    """The device is not in the state a pulse needs: nothing (more) plays."""


def say(*parts) -> None:
    print(*parts, flush=True)


def ask(question: str) -> str:
    """A typed answer ("" when there is nobody to type one)."""
    try:
        got = input(f"{question} ").strip()
    except EOFError:
        got = ""
    return got


def confirm(question: str) -> bool:
    return ask(f"{question} Type YES to go on:").lower() == "yes"


def choose(question: str, options: str = "abc") -> str:
    """One of `options`, typed on its own -- "cut immediately" is not a
    "c". Asks again up to twice; "" when no such answer came."""
    for _ in range(3):
        got = ask(f"{question} Type {', '.join(options[:-1])} or {options[-1]}:").lower()
        if len(got) == 1 and got in options:
            return got
        if got == "":
            return ""
        say(f"Just the letter, please ({' / '.join(options)}).")
    return ""


async def precise_sleep_until(deadline: float) -> None:
    """asyncio's own sleep rounds up to Windows' 15.6 ms clock step; the
    last stretch is spun so the beat lands on the millisecond."""
    rest = deadline - time.perf_counter()
    if rest > 0.02:
        await asyncio.sleep(rest - 0.018)
    while time.perf_counter() < deadline:
        await asyncio.sleep(0)


async def find(address: str, seconds: float):
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    coyotes = []
    for addr, (dev, adv) in found.items():
        name = (adv.local_name or dev.name or "").strip()
        if address and addr.lower() == address.lower():
            return dev, name, adv.rssi
        if name == proto.DEVICE_NAME:
            coyotes.append((adv.rssi if adv.rssi is not None else -999, dev, name))
    if address or not coyotes:
        return None, "", None
    if len(coyotes) > 1:
        say(f"{len(coyotes)} Coyotes found; taking the nearest. Give an address "
            "(see `scan`) if that isn't yours.")
    rssi, dev, name = max(coyotes, key=lambda c: c[0])
    return dev, name, rssi


class Session:
    """One connected Coyote: frames out on a 100 ms beat, answers in."""

    def __init__(self, client, report: dict):
        self.client = client
        self.report = report
        self.t0 = time.perf_counter()
        self.heard = []                 # (seconds, seq, a, b)
        self.last = None                # the newest (a, b) the device said
        self.seq = 0
        self.next_at = time.perf_counter()
        self.write_ms = []
        self.gaps_ms = []
        self._last_write = None

    def _on_notify(self, _char, data: bytearray) -> None:
        raw = bytes(data)
        parsed = proto.decode_b1(raw)
        at = round(time.perf_counter() - self.t0, 3)
        if parsed is None:
            say(f"  [{at:7.3f}] <- {raw.hex()} (not a B1)")
            self.report.setdefault("other_notifications", []).append([at, raw.hex()])
            return
        self.heard.append((at,) + parsed)
        self.last = (parsed[1], parsed[2])
        self.report.setdefault("b1", []).append([at, *parsed])
        say(f"  [{at:7.3f}] <- B1 sequence {parsed[0]}: A={parsed[1]} B={parsed[2]}")

    async def start(self) -> None:
        await self.client.start_notify(proto.NOTIFY_UUID, self._on_notify)

    async def battery(self):
        try:
            data = await self.client.read_gatt_char(proto.BATTERY_UUID)
            return int(data[0]) if data else None
        except Exception as e:  # noqa: BLE001
            return f"unreadable ({e})"

    def new_seq(self) -> int:
        self.seq = self.seq % 15 + 1
        return self.seq

    async def frame(self, seq=0, mode_a=proto.MODE_KEEP, mode_b=proto.MODE_KEEP,
                    strength_a=0, strength_b=0, intensity_a=0, intensity_b=0,
                    period=proto.PERIOD_MIN, quiet=True) -> None:
        """One B0 on the beat. A strength setting is capped at this probe's
        ceiling here, whatever the caller computed."""
        await precise_sleep_until(self.next_at)
        self.next_at = max(self.next_at, time.perf_counter() - proto.FRAME_S) + proto.FRAME_S
        data = proto.encode_b0(seq, mode_a, mode_b,
                               min(MAX_STRENGTH, max(0, int(strength_a))),
                               min(MAX_STRENGTH, max(0, int(strength_b))),
                               period, intensity_a, period, intensity_b)
        started = time.perf_counter()
        await self.client.write_gatt_char(proto.WRITE_UUID, data, response=False)
        done = time.perf_counter()
        self.write_ms.append((done - started) * 1000.0)
        if self._last_write is not None:
            self.gaps_ms.append((started - self._last_write) * 1000.0)
        self._last_write = started
        if not quiet:
            say(f"  [{started - self.t0:7.3f}] -> {proto.describe(data)}")

    async def silent(self, seconds: float) -> None:
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            await self.frame()

    async def change(self, mode_a, strength_a, mode_b, strength_b):
        """One strength change with a sequence number; silent frames until
        its answer or ANSWER_WAIT_S. Returns the answer or None."""
        seq = self.new_seq()
        before = len(self.heard)
        await self.frame(seq, mode_a, mode_b, strength_a, strength_b, quiet=False)
        end = time.perf_counter() + ANSWER_WAIT_S
        while time.perf_counter() < end:
            for item in self.heard[before:]:
                if item[1] == seq:
                    return item
            await self.frame()
        for item in self.heard[before:]:
            if item[1] == seq:
                return item
        return None

    async def zero(self) -> bool:
        """Both strengths to 0, twice (the last thing every command does).
        True only if both writes went out."""
        sent = 0
        for _ in range(2):
            try:
                data = proto.silent_b0(self.new_seq(), proto.MODE_SET, proto.MODE_SET, 0, 0)
                await self.client.write_gatt_char(proto.WRITE_UUID, data, response=False)
                sent += 1
                await asyncio.sleep(0.1)
            except Exception:  # noqa: BLE001
                break
        return sent == 2

    def check_low(self) -> None:
        """Nothing plays while the device reports more than the ceiling
        (a wheel turned up mid-pulse)."""
        if self.last is not None and max(self.last) > MAX_STRENGTH:
            raise Abort(f"the Coyote reports strength {max(self.last)}, past this "
                        f"probe's {MAX_STRENGTH}")

    async def arm(self, channel: str, strength: int) -> int:
        """The only way to a pulse: the device says 0 on both channels, then
        says exactly `strength` on the one asked for. Anything else --
        no answer, another number -- raises Abort and nothing plays."""
        strength = max(0, min(MAX_STRENGTH, int(strength)))
        zero = await self.change(proto.MODE_SET, 0, proto.MODE_SET, 0)
        if zero is None or (zero[2], zero[3]) != (0, 0):
            raise Abort("the Coyote didn't confirm strength 0 "
                        f"({'no answer' if zero is None else zero[2:]})")
        if channel == "A":
            up = await self.change(proto.MODE_SET, strength, proto.MODE_KEEP, 0)
            want = (strength, 0)
        else:
            up = await self.change(proto.MODE_KEEP, 0, proto.MODE_SET, strength)
            want = (0, strength)
        if up is None or (up[2], up[3]) != want:
            raise Abort(f"asked for {want}, the Coyote says "
                        f"{'nothing' if up is None else up[2:]}")
        return strength

    async def play(self, channel: str, seconds: float, hz: int, rise_s: float = 1.0,
                   end_silent: bool = True) -> None:
        """Intensity ramps in over rise_s, holds, and is gone in one frame
        (or, without end_silent, the last frame sent is a full one). Only
        after arm()."""
        period = proto.period_byte(proto.period_from_hz(hz))
        end = time.perf_counter() + max(0.2, min(MAX_SECONDS, seconds))
        out = 0.0
        step = 100.0 * proto.SLICE_S / max(0.1, rise_s)
        while time.perf_counter() < end:
            self.check_low()
            vals = []
            for _ in range(proto.SLICES):
                out = min(100.0, out + step)
                vals.append(int(round(out)))
            a, b = (vals, 0) if channel == "A" else (0, vals)
            await self.frame(intensity_a=a, intensity_b=b, period=period)
        if end_silent:
            await self.frame()


async def end(s: Session) -> None:
    """Zero, and say what really happened. A Ctrl+C still waiting to be
    delivered (pressed at a prompt) would land on the first await here and
    skip the zero: it is taken off first, and the zero tried again."""
    task = asyncio.current_task()
    if task is not None and hasattr(task, "uncancel"):
        while task.cancelling():
            task.uncancel()
    ok = False
    for _ in range(3):
        try:
            ok = await s.zero()
            break
        except asyncio.CancelledError:
            continue
    if ok:
        say("both strengths set to 0")
    else:
        say("COULD NOT SET THE STRENGTH TO 0: turn both wheels down, or switch "
            "the Coyote off.")


# ---- the single questions ------------------------------------------------

async def do_gatt(s: Session) -> None:
    wanted = {proto.WRITE_UUID: "commands (write)", proto.NOTIFY_UUID: "answers (notify)",
              proto.BATTERY_UUID: "battery"}
    seen = {}
    for service in s.client.services:
        say(f"service {service.uuid}")
        for ch in service.characteristics:
            note = wanted.get(ch.uuid.lower(), "")
            say(f"   {ch.uuid}  {','.join(ch.properties):28s} {note}")
            if note:
                seen[ch.uuid.lower()] = {
                    "properties": list(ch.properties),
                    "max_write_without_response": getattr(
                        ch, "max_write_without_response_size", None)}
    missing = [name for uuid, name in wanted.items() if uuid not in seen]
    s.report["gatt"] = {"found": seen, "missing": missing}
    say("all three characteristics are there" if not missing else f"MISSING: {missing}")


async def do_listen(s: Session, seconds: float) -> None:
    say(f"Listening for {seconds:.0f} s with silent frames. Turn a wheel a click "
        "up, then back down.")
    before = len(s.heard)
    await s.silent(seconds)
    wheel = [h for h in s.heard[before:] if h[1] == 0]
    s.report["listen"] = {"seconds": seconds, "wheel_reports": len(wheel)}
    say(f"{len(wheel)} report(s) with sequence 0." if wheel else
        "No report. If you turned a wheel, the device doesn't say so -- tell the engine's author.")


async def do_query(s: Session) -> None:
    say("A frame that changes nothing but carries a sequence number:")
    answer = await s.change(proto.MODE_KEEP, 0, proto.MODE_KEEP, 0)
    s.report["query"] = {"answered": answer is not None,
                         "strength": list(answer[2:]) if answer else None}
    say(f"answered: A={answer[2]} B={answer[3]}" if answer else
        "no answer: the strength can't be read without changing it")


async def do_zero(s: Session) -> None:
    say("Setting both strengths to 0:")
    first = await s.change(proto.MODE_SET, 0, proto.MODE_SET, 0)
    say("...and once more, now that it is 0:")
    second = await s.change(proto.MODE_SET, 0, proto.MODE_SET, 0)
    s.report["zero"] = {"first_answered": first is not None,
                        "answered_when_already_zero": second is not None,
                        "after": list(first[2:]) if first else None}
    say(f"first: {'answered' if first else 'NO ANSWER'}, "
        f"when already 0: {'answered' if second else 'no answer'}")
    if first is None:
        say("IMPORTANT: OGP plays nothing until the Coyote has said 0. With no "
            "answer it will stay silent -- tell the engine's author.")


async def do_limit(s: Session, a: int, b: int, fbal: int, ibal: int) -> None:
    a, b = max(0, min(proto.STRENGTH_MAX, a)), max(0, min(proto.STRENGTH_MAX, b))
    data = proto.encode_bf(a, b, fbal, fbal, ibal, ibal)
    say(f"-> {proto.describe(data)}   (the device keeps this)")
    await s.client.write_gatt_char(proto.WRITE_UUID, data, response=False)
    await s.silent(0.3)
    s.report["limit"] = {"written": [a, b], "frequency_balance": fbal,
                         "intensity_balance": ibal}
    if max(a, b) >= MAX_STRENGTH:
        # asking past it would mean asking past this probe's own ceiling
        say(f"written. (Whether it holds is only tested for limits under {MAX_STRENGTH}.)")
        return
    ask_for = min(MAX_STRENGTH, max(a, b) + 10)
    say(f"Asking for {ask_for} on both, with the wave silent (nothing is felt):")
    answer = await s.change(proto.MODE_SET, ask_for, proto.MODE_SET, ask_for)
    held = bool(answer) and answer[2] <= a and answer[3] <= b
    s.report["limit"].update(asked=ask_for, answer=list(answer[2:]) if answer else None,
                             held=held)
    say("the limit held" if held else f"THE LIMIT DID NOT HOLD: {answer}")
    await s.change(proto.MODE_SET, 0, proto.MODE_SET, 0)


async def do_pulse(s: Session, channel: str, strength: int, seconds: float, hz: int) -> None:
    strength = max(0, min(MAX_STRENGTH, strength))
    seconds = max(0.2, min(MAX_SECONDS, seconds))
    if not confirm(f"Channel {channel} will play at strength {strength} for {seconds:g} s, "
                   f"{hz} pulses a second. Pads on, below the waist?"):
        say("skipped")
        s.report["pulse"] = {"skipped": True}
        return
    out: dict = {"channel": channel, "strength": strength, "seconds": seconds, "hz": hz}
    s.report["pulse"] = out
    try:
        await s.arm(channel, strength)
        await s.play(channel, seconds, hz)
    except Abort as e:
        out["aborted"] = str(e)
        say(f"NOT PLAYED / STOPPED: {e}")
        await end(s)                # now, not after the next prompt
        return
    back = await s.change(proto.MODE_SET, 0, proto.MODE_SET, 0)
    out["back_to_zero"] = list(back[2:]) if back else None
    out["felt"] = ask("What did you feel? (enter = nothing to add)")


async def do_deadman(s: Session, channel: str, strength: int, hz: int) -> None:
    strength = max(0, min(MAX_STRENGTH, strength))
    if not confirm(f"Channel {channel} will play at strength {strength} for 2 s, then OGP "
                   "stops sending for 3 s while staying connected. Pads on?"):
        say("skipped")
        s.report["deadman"] = {"skipped": True}
        return
    out: dict = {"channel": channel, "strength": strength}
    s.report["deadman"] = out
    try:
        await s.arm(channel, strength)
        # no closing silent frame this time: the last one sent is a full one
        await s.play(channel, 2.0, hz, rise_s=0.5, end_silent=False)
    except Abort as e:
        out["aborted"] = str(e)
        say(f"NOT PLAYED / STOPPED: {e}")
        await end(s)                # now, not after the next prompt
        return
    say("...not sending now, for 3 s...")
    await asyncio.sleep(3.0)
    s.next_at = time.perf_counter()
    await s.change(proto.MODE_SET, 0, proto.MODE_SET, 0)
    note = choose("When OGP stopped sending: did the feeling stop at once (a), fade "
                  "within a second (b), or keep going the whole 3 s (c)?")
    out["answer"] = note
    if note == "c":
        say("IMPORTANT: the output did not end by itself. Tell the engine's author "
            "before using OGP with this Coyote.")


async def drop_test(dev, report: dict, channel: str, strength: int, hz: int) -> None:
    """Plays, then drops the Bluetooth link with no goodbye -- what a crash
    of the app or the PC does -- and looks at what the Coyote did: asks
    what was felt, reconnects, and reads the strength it was left at.
    Anything that goes wrong before the cut zeroes first."""
    strength = max(0, min(MAX_STRENGTH, strength))
    if not confirm(f"Channel {channel} will play at strength {strength} for 2 s, then the "
                   "Bluetooth link is cut without warning. If it keeps playing, turn the "
                   "wheel down or switch the Coyote off. Pads on?"):
        say("skipped")
        report["drop"] = {"skipped": True}
        return
    out: dict = {"channel": channel, "strength": strength}
    report["drop"] = out
    client = BleakClient(dev, timeout=15.0)
    await client.connect()
    s = Session(client, report)
    cut = False
    try:
        await s.start()
        await s.arm(channel, strength)
        await s.play(channel, 2.0, hz, rise_s=0.5, end_silent=False)
        cut = True                               # from here on: no zero, that is the test
    except Abort as e:
        out["aborted"] = str(e)
        say(f"NOT PLAYED / STOPPED: {e}")
    finally:
        if not cut:
            await end(s)                         # an error, Ctrl+C, an abort: zero first
        await client.disconnect()
    if not cut:
        return
    say("...link cut...")
    await asyncio.sleep(3.0)
    out["answer"] = choose("When the link was cut: did the feeling stop at once (a), "
                           "fade within a second (b), or keep going (c)?")
    say("Reconnecting to read what it was left at...")
    again, _name, _rssi = await find(dev.address, 8.0)
    if again is None:
        say("Not found again. Switch it off and on; its strength is unknown.")
        out["reconnected"] = False
        return
    async with BleakClient(again, timeout=15.0) as client2:
        s2 = Session(client2, report)
        await s2.start()
        try:
            answer = await s2.change(proto.MODE_KEEP, 0, proto.MODE_KEEP, 0)
            out["reconnected"] = True
            out["strength_after"] = list(answer[2:]) if answer else None
            say(f"strength after the drop: {answer[2:] if answer else 'not readable'}")
        finally:
            await end(s2)
    if out["answer"] == "c":
        say("IMPORTANT: it kept playing with the link gone. Tell the engine's author "
            "before using OGP with this Coyote.")


async def do_timing(s: Session, frames: int) -> None:
    s.write_ms.clear()
    s.gaps_ms.clear()
    s._last_write = None
    say(f"{frames} silent frames on the 100 ms beat...")
    for _ in range(frames):
        await s.frame()
    gaps = s.gaps_ms or [0.0]
    writes = s.write_ms or [0.0]
    out = {"frames": frames,
           "gap_ms": {"mean": round(statistics.mean(gaps), 2), "min": round(min(gaps), 2),
                      "max": round(max(gaps), 2),
                      "stdev": round(statistics.pstdev(gaps), 2)},
           "write_ms": {"mean": round(statistics.mean(writes), 2),
                        "max": round(max(writes), 2)}}
    s.report["timing"] = out
    say(json.dumps(out, indent=2))


async def do_bench(s: Session, args) -> None:
    say("\n== 1 of 8: what it has ==")
    await do_gatt(s)
    say("\n== 2 of 8: can the strength be read without changing it ==")
    await do_query(s)
    say("\n== 3 of 8: zero ==")
    await do_zero(s)
    say("\n== 4 of 8: the wheel ==")
    await do_listen(s, 12.0)
    say("\n== 5 of 8: the beat ==")
    await do_timing(s, 50)
    say("\n== 6 of 8: the soft limit ==")
    if confirm("This writes a soft limit of 20 on both channels and the DG-Lab "
               "default balance (160 / 0) to the Coyote, which keeps them -- set "
               "your own again afterwards in the DG-Lab app. Nothing is felt."):
        await do_limit(s, 20, 20, 160, 0)
    else:
        s.report["limit"] = {"skipped": True}
    say("\n== 7 of 8: output ==")
    say("From here on it is felt. Pads on, below the waist, the wheel untouched.")
    await do_pulse(s, args.channel, args.strength, 2.0, args.hz)
    await do_deadman(s, args.channel, args.strength, args.hz)


async def run(args) -> int:
    report = {"command": args.command, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
              "args": {k: v for k, v in vars(args).items() if k != "command"}}
    if args.command == "scan":
        found = await BleakScanner.discover(timeout=args.seconds, return_adv=True)
        rows = []
        for addr, (dev, adv) in sorted(found.items(), key=lambda kv: -(kv[1][1].rssi or -999)):
            name = (adv.local_name or dev.name or "").strip()
            if name == proto.DEVICE_NAME or name.startswith(("47L", "D-LAB")):
                rows.append((addr, name, adv.rssi))
        for addr, name, rssi in rows:
            kind = "Coyote 3.0" if name == proto.DEVICE_NAME else "another DG-Lab device"
            say(f"{addr}  {name:12s} {rssi} dBm  {kind}")
        if not rows:
            say("No DG-Lab device found. Is it on, and the DG-Lab app closed? "
                + proto.HIDDEN_NAME_HINT)
        return 0 if rows else 1

    say("Looking for the Coyote...")
    dev, name, rssi = await find(getattr(args, "address", "") or "", 8.0)
    if dev is None:
        say("Not found. Is it on, and the DG-Lab app closed or disconnected from it? "
            + proto.HIDDEN_NAME_HINT)
        return 1
    say(f"{dev.address}  {name}  {rssi} dBm")
    report["device"] = {"address": dev.address, "name": name, "rssi": rssi}
    code = 0
    if args.command == "drop":
        try:
            await drop_test(dev, report, args.channel, args.strength, args.hz)
        except (KeyboardInterrupt, asyncio.CancelledError):
            say("\ninterrupted. If it is still playing, turn the wheel down.")
            report["interrupted"] = True
            code = 130
        except Exception as e:  # noqa: BLE001
            say(f"\nFAILED: {e!r}. If it is still playing, turn the wheel down.")
            report["error"] = repr(e)
            code = 1
        return save(report, args.command, code)
    async with BleakClient(dev, timeout=15.0) as client:
        s = Session(client, report)
        await s.start()
        report["battery"] = await s.battery()
        say(f"battery: {report['battery']}")
        try:
            if args.command == "gatt":
                await do_gatt(s)
            elif args.command == "listen":
                await do_listen(s, args.seconds)
            elif args.command == "query":
                await do_query(s)
            elif args.command == "zero":
                await do_zero(s)
            elif args.command == "limit":
                await do_limit(s, args.a, args.b, args.frequency_balance,
                               args.intensity_balance)
            elif args.command == "pulse":
                await do_pulse(s, args.channel, args.strength, args.seconds, args.hz)
            elif args.command == "deadman":
                await do_deadman(s, args.channel, args.strength, args.hz)
            elif args.command == "timing":
                await do_timing(s, args.frames)
            elif args.command == "bench":
                await do_bench(s, args)
        except (KeyboardInterrupt, asyncio.CancelledError):
            say("\ninterrupted")
            report["interrupted"] = True
            code = 130
        except Exception as e:  # noqa: BLE001
            say(f"\nFAILED: {e!r}")
            report["error"] = repr(e)
            code = 1
        finally:
            await end(s)
    if args.command == "bench" and code == 0:
        say("\n== 8 of 8: the link cut mid-pulse ==")
        try:
            await drop_test(dev, report, args.channel, args.strength, args.hz)
        except (KeyboardInterrupt, asyncio.CancelledError):
            say("\ninterrupted. If it is still playing, turn the wheel down.")
            report["interrupted"] = True
            code = 130
        except Exception as e:  # noqa: BLE001
            say(f"\nFAILED: {e!r}. If it is still playing, turn the wheel down.")
            report["error"] = repr(e)
            code = 1
    return save(report, args.command, code)


def save(report: dict, command: str, code: int) -> int:
    try:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        path = OUT_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{command}.json"
        path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        say(f"saved {path}")
    except OSError as e:
        say(f"(report not saved: {e})")
    return code


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Bluetooth probe for the DG-Lab Coyote 3.0")
    sub = ap.add_subparsers(dest="command", required=True)

    def device(p, channel=False):
        p.add_argument("address", nargs="?", default="",
                       help="Bluetooth address (default: the nearest Coyote)")
        if channel:
            p.add_argument("--channel", choices=("A", "B"), default="A")
            p.add_argument("--strength", type=int, default=5,
                           help=f"0-{MAX_STRENGTH} (default 5)")
            p.add_argument("--hz", type=int, default=100, help="pulses a second, 1-100")
        return p

    sub.add_parser("scan").add_argument("--seconds", type=float, default=8.0)
    device(sub.add_parser("bench"), channel=True)
    device(sub.add_parser("gatt"))
    device(sub.add_parser("listen")).add_argument("--seconds", type=float, default=20.0)
    device(sub.add_parser("query"))
    device(sub.add_parser("zero"))
    p = device(sub.add_parser("limit"))
    p.add_argument("--a", type=int, required=True)
    p.add_argument("--b", type=int, required=True)
    p.add_argument("--frequency-balance", type=int, default=160)
    p.add_argument("--intensity-balance", type=int, default=0)
    device(sub.add_parser("pulse"), channel=True).add_argument(
        "--seconds", type=float, default=2.0)
    device(sub.add_parser("deadman"), channel=True)
    device(sub.add_parser("drop"), channel=True)
    device(sub.add_parser("timing")).add_argument("--frames", type=int, default=100)
    args = ap.parse_args(argv)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
