"""How many commands a second a Lovense toy really takes over Bluetooth.

Buttplug answers "Ok" as soon as a command is in its queue, so OGP can't see a
toy falling behind. This probe talks to the toy directly (bleak, no engine)
and times the toy's own reply to each command: newer firmware answers "OK;",
older (the Gemini's type N, firmware 30) echoes the command back
("Vibrate1:2;"). It sends the way the engine does for a two-motor Lovense
(`LovenseDualActuator`): `Vibrate1:x;` and `Vibrate2:x;` back to back, one
write without response each, a pair every period -- at a few rates, gently.

    python tools/lovense_probe.py                    # LVS-N01 (the Gemini)
    python tools/lovense_probe.py --name LVS-Domi    # another Lovense
    python tools/lovense_probe.py --rates 6,10,14,20,27 --seconds 6 --level 2

Close OGP (or let go of the toy) first: one connection per toy. THE TOY
VIBRATES during the test, at --level / 20 (default 2 = 10 %).

Per rate it reports how many writes went out, how many replies came back and
at what rate, each write's lag (send to its reply, early vs late in the
stage) and how long after the stop the last reply came. A toy keeping up
keeps one round trip of lag; a toy falling behind has a lag that grows
through the stage. The write durations say whether
Windows pushes back (long awaits) or queues silently (short ones).

Where Windows 11 offers it, the link's connection interval is printed, and a
last stage repeats the fastest rate with Windows asked for its
throughput-optimised connection parameters.
"""

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
from pathlib import Path

try:
    from bleak import BleakClient, BleakScanner
except ImportError:
    print("This probe needs bleak (it is in OGP's requirements.txt).")
    sys.exit(2)

LOVENSE_SERVICE = re.compile(
    r"^([0-9a-f]{4})0001-002[34]-4bd4-bbd5-a6920e4c5653$")
OLD_SERVICES = {
    "0000fff0-0000-1000-8000-00805f9b34fb",
    "6e400001-b5a3-f393-e0a9-e50e24dcca9e",
}
STALL_S = 4.0         # no OK for this long after the last send: stop waiting
DRAIN_CAP_S = 120.0   # never wait longer than this for a stage's OKs


def now() -> float:
    return time.perf_counter()


class Probe:
    def __init__(self, client: BleakClient, tx, rx):
        self.client = client
        self.tx = tx
        self.rx = rx
        self._buf = ""
        self.replies: list[tuple[float, str]] = []   # (time, token)
        self.acks: list[tuple[float, str]] = []      # OK or an echo
        self._reply_event = asyncio.Event()

    # ---- the link ------------------------------------------------------
    def on_notify(self, _char, data: bytearray):
        t = now()
        self._buf += bytes(data).decode("ascii", errors="replace")
        while ";" in self._buf:
            token, self._buf = self._buf.split(";", 1)
            token = token.strip()
            self.replies.append((t, token))
            if token.upper() == "OK" or token.startswith("Vibrate"):
                self.acks.append((t, token))
            self._reply_event.set()

    async def write(self, text: str) -> float:
        """One write without response; returns how long Windows held us."""
        t0 = now()
        await self.client.write_gatt_char(self.tx, text.encode("ascii"),
                                          response=False)
        return now() - t0

    async def ask(self, text: str, timeout: float = 2.0):
        """Send and wait for the next reply token. (token or None, rtt s)."""
        n = len(self.replies)
        self._reply_event.clear()
        t0 = now()
        await self.write(text)
        end = t0 + timeout
        while len(self.replies) <= n and now() < end:
            self._reply_event.clear()
            try:
                await asyncio.wait_for(self._reply_event.wait(),
                                       timeout=max(0.0, end - now()))
            except asyncio.TimeoutError:
                break
        if len(self.replies) > n:
            t, token = self.replies[n]
            return token, t - t0
        return None, now() - t0

    # ---- stages --------------------------------------------------------
    async def round_trips(self, count: int = 12, level: int = 0):
        """Commands one at a time, each waiting for its OK."""
        rtts, tokens = [], []
        for i in range(count):
            token, rtt = await self.ask(f"Vibrate{1 + i % 2}:{level};")
            tokens.append(token)
            if token is not None:
                rtts.append(rtt * 1000.0)
            await asyncio.sleep(0.05)
        return rtts, tokens

    async def rate_stage(self, writes_per_s: float, seconds: float, level: int):
        """Pairs of Vibrate1/Vibrate2 every 2/writes_per_s seconds."""
        period = 2.0 / writes_per_s
        pairs = max(1, int(round(seconds / period)))
        ack_before = len(self.acks)
        sent: list[tuple[float, str]] = []
        write_holds = []
        t_start = now()
        for k in range(pairs):
            due = t_start + k * period
            wait = due - now()
            if wait > 0:
                await asyncio.sleep(wait)
            # Alternate level and level+1 so every write is a real change,
            # as the router's jitter makes it in play.
            a = level + (k % 2)
            b = level + ((k + 1) % 2)
            for text in (f"Vibrate1:{a};", f"Vibrate2:{b};"):
                write_holds.append(await self.write(text) * 1000.0)
                sent.append((now(), text[:-1]))
        t_last_send = sent[-1][0]
        # Let go: zero both motors (two more writes, as the engine would).
        for text in ("Vibrate1:0;", "Vibrate2:0;"):
            write_holds.append(await self.write(text) * 1000.0)
            sent.append((now(), text[:-1]))
        t_stop_sent = sent[-1][0]
        # Wait for the replies to drain.
        while True:
            got = len(self.acks) - ack_before
            if got >= len(sent):
                break
            last = self.acks[-1][0] if got else t_stop_sent
            if now() - max(last, t_stop_sent) > STALL_S:
                break
            if now() - t_stop_sent > DRAIN_CAP_S:
                break
            await asyncio.sleep(0.05)
        acks = self.acks[ack_before:]
        # Pair replies with writes in order; an echo that doesn't match the
        # write it should answer means that write was lost.
        lags, lost, i = [], 0, 0
        for t_ack, token in acks:
            while i < len(sent) and token.upper() != "OK" and sent[i][1] != token:
                lost += 1
                i += 1
            if i >= len(sent):
                break
            lags.append((sent[i][0] - t_start, (t_ack - sent[i][0]) * 1000.0))
            i += 1
        lost += len(sent) - i
        span_send = t_last_send - t_start
        res = {
            "asked_writes_per_s": round(writes_per_s, 1),
            "sent": len(sent),
            "sent_per_s": round((len(sent) - 3) / span_send, 1) if span_send > 0 else None,
            "acks": len(acks),
            "lost": lost,
            "write_hold_ms_median": round(statistics.median(write_holds), 1),
            "write_hold_ms_max": round(max(write_holds), 1),
        }
        if len(acks) >= 2:
            span_ack = acks[-1][0] - acks[0][0]
            res["ack_per_s"] = round((len(acks) - 1) / span_ack, 1) if span_ack > 0 else None
            res["last_reply_after_stop_ms"] = round((acks[-1][0] - t_stop_sent) * 1000.0)
        if lags:
            ms = [lag for _, lag in lags]
            first = [lag for t, lag in lags if t < span_send / 3] or ms
            last = [lag for t, lag in lags if t >= span_send * 2 / 3] or ms
            res["lag_ms_median"] = round(statistics.median(ms), 1)
            res["lag_ms_max"] = round(max(ms), 1)
            res["lag_ms_first_third"] = round(statistics.median(first), 1)
            res["lag_ms_last_third"] = round(statistics.median(last), 1)
        return res

    def connection_parameters(self):
        dev = getattr(getattr(self.client, "_backend", None), "_requester", None)
        if dev is None:
            return None
        try:
            p = dev.get_connection_parameters()
            return {
                "interval_ms": round(p.connection_interval * 1.25, 2),
                "latency": p.connection_latency,
                "timeout_ms": p.link_timeout * 10,
            }
        except Exception as exc:  # older Windows / bindings
            return {"error": str(exc)}

    def request_throughput(self):
        dev = getattr(getattr(self.client, "_backend", None), "_requester", None)
        if dev is None:
            return None, "no WinRT device"
        try:
            from winrt.windows.devices.bluetooth import (
                BluetoothLEPreferredConnectionParameters as Pref)
            req = dev.request_preferred_connection_parameters(Pref.throughput_optimized)
            return req, str(req.status)
        except Exception as exc:
            return None, str(exc)


def summary(res: dict) -> str:
    return (f"sent {res['sent']} ({res['sent_per_s']}/s), replies {res['acks']} "
            f"({res.get('ack_per_s')}/s), lost {res['lost']}, lag median "
            f"{res.get('lag_ms_median')} ms (first third {res.get('lag_ms_first_third')}, "
            f"last third {res.get('lag_ms_last_third')}, max {res.get('lag_ms_max')}), "
            f"last reply {res.get('last_reply_after_stop_ms')} ms after stop, "
            f"write hold {res['write_hold_ms_median']} / {res['write_hold_ms_max']} ms")


def pick_endpoints(client: BleakClient):
    for service in client.services:
        uuid = service.uuid.lower()
        m = LOVENSE_SERVICE.match(uuid)
        if not m and uuid not in OLD_SERVICES:
            continue
        tx = rx = None
        for ch in service.characteristics:
            props = set(ch.properties)
            if rx is None and ("notify" in props or "indicate" in props):
                rx = ch
            if tx is None and ("write-without-response" in props or "write" in props):
                tx = ch
        if tx and rx:
            return service, tx, rx
    return None, None, None


async def run(args) -> dict:
    report: dict = {"name": args.name, "address": args.address,
                    "level": args.level, "started": time.strftime("%Y-%m-%d %H:%M:%S")}

    def match(dev, adv):
        if args.address:
            return dev.address.upper() == args.address.upper()
        return (dev.name or adv.local_name or "") == args.name

    print(f"Looking for {args.address or args.name} ({args.scan:.0f} s) ...")
    device = await BleakScanner.find_device_by_filter(match, timeout=args.scan)
    if device is None:
        print("Not found. Is it switched on, and has OGP / Intiface let go of it?")
        report["error"] = "not found"
        return report
    report["address"] = device.address
    print(f"Found {device.name} at {device.address}; connecting ...")

    async with BleakClient(device, timeout=20.0) as client:
        service, tx, rx = pick_endpoints(client)
        if tx is None:
            report["error"] = "no Lovense service"
            report["services"] = [s.uuid for s in client.services]
            print("No Lovense service found:", report["services"])
            return report
        report["service"] = service.uuid
        report["tx"] = {"uuid": tx.uuid, "props": list(tx.properties)}
        report["rx"] = {"uuid": rx.uuid, "props": list(rx.properties)}
        probe = Probe(client, tx, rx)
        await client.start_notify(rx, probe.on_notify)
        try:
            token, rtt = await probe.ask("DeviceType;")
            report["device_type"] = token
            token, _ = await probe.ask("Battery;")
            report["battery"] = token
            report["link"] = probe.connection_parameters()
            print(f"  DeviceType {report['device_type']}  battery {report['battery']}  "
                  f"link {report['link']}")

            rtts, tokens = await probe.round_trips()
            report["round_trip_ms"] = {
                "median": round(statistics.median(rtts), 1) if rtts else None,
                "min": round(min(rtts), 1) if rtts else None,
                "max": round(max(rtts), 1) if rtts else None,
                "replies": sorted({str(t) for t in tokens}),
            }
            print(f"  one at a time: round trip {report['round_trip_ms']}")
            if not rtts or any(t is None for t in tokens):
                print("  !! the toy didn't answer every command -- "
                      "the reply counts below can't be trusted")

            report["stages"] = []
            for rate in args.rates:
                print(f"  {rate:>4} writes/s for {args.seconds:.0f} s ...", end="", flush=True)
                res = await probe.rate_stage(rate, args.seconds, args.level)
                report["stages"].append(res)
                print(" " + summary(res))
                await asyncio.sleep(1.5)
                if (res.get("last_reply_after_stop_ms") or 0) > args.give_up_tail * 1000:
                    print(f"  tail over {args.give_up_tail:.0f} s -- not going faster")
                    break

            if args.fast_link and report["stages"]:
                req, status = probe.request_throughput()
                report["fast_link_request"] = status
                await asyncio.sleep(1.0)
                report["link_fast"] = probe.connection_parameters()
                print(f"  asked Windows for throughput-optimised link: {status}; "
                      f"link now {report['link_fast']}")
                rate = report["stages"][-1]["asked_writes_per_s"]
                print(f"  {rate:>4} writes/s again ...", end="", flush=True)
                res = await probe.rate_stage(rate, args.seconds, args.level)
                res["fast_link"] = True
                report["stages"].append(res)
                print(" " + summary(res))
                if req is not None:
                    try:
                        req.close()
                    except Exception:
                        pass
        finally:
            for text in ("Vibrate:0;", "Vibrate1:0;", "Vibrate2:0;"):
                try:
                    await client.write_gatt_char(tx, text.encode("ascii"), response=False)
                except Exception:
                    pass
            await asyncio.sleep(0.5)
            report["other_replies"] = sorted(
                {tok for _, tok in probe.replies
                 if tok.upper() != "OK" and not tok.startswith("Vibrate")})
    return report


def main():
    ap = argparse.ArgumentParser(description="Measure a Lovense toy's command rate.")
    ap.add_argument("--name", default="LVS-N01", help="advertised name (default LVS-N01)")
    ap.add_argument("--address", help="Bluetooth address instead of the name")
    ap.add_argument("--rates", default="6,10,14,20,27",
                    help="writes per second to try, in order (default 6,10,14,20,27)")
    ap.add_argument("--seconds", type=float, default=6.0, help="per rate (default 6)")
    ap.add_argument("--level", type=int, default=2,
                    help="strength out of 20 (default 2; alternates with +1)")
    ap.add_argument("--scan", type=float, default=20.0, help="scan time (default 20)")
    ap.add_argument("--give-up-tail", type=float, default=15.0,
                    help="stop going faster once the tail passes this (s)")
    ap.add_argument("--fast-link", action="store_true",
                    help="repeat the last rate with a throughput-optimised link")
    ap.add_argument("--out", default="lovense_probe_report.json")
    args = ap.parse_args()
    args.rates = [float(r) for r in args.rates.split(",") if r.strip()]
    args.level = max(0, min(18, args.level))
    report = asyncio.run(run(args))
    Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Report written to {args.out}")
    return 0 if "error" not in report else 1


if __name__ == "__main__":
    sys.exit(main())
