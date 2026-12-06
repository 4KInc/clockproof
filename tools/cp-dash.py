#!/usr/bin/env python3
"""Live terminal dashboard for the car: reads /dev/odo/status on the Pi once a
second over one ssh connection and shows the odometer, the witness, the chain
head, the registry anchor, the alarms and the sampler's timing.

    cp-dash.py [--host qnxuser@qnxpi.local] [--interval 1]
    cp-dash.py --replay status.jsonl [--interval 0.5]   # recorded status lines
    cp-dash.py --once [--plain]                          # one frame as text, then exit

Colours: green when nothing is flagged; amber for a suspected blocker, a scaled
feed, a sampler gap, missed samples or no data; red once the notary has signed
(or rate-limited) a refused write since it started. The dashboard only displays
what the notary reports. It decides nothing and writes nothing to the car.
Times in the event list are the Mac's clock (the Pi has no RTC).
"""
import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time

OK, WARN, ALERT = 0, 1, 2
LEVEL_NAME = {OK: "OK", WARN: "WARNING", ALERT: "ALERT"}
STALE_S = 3.5
SSH_OPTS = ["-o", "MACs=hmac-sha2-256", "-o", "ServerAliveInterval=5", "-o", "ConnectTimeout=5"]


def parse(line):
    """One status line -> dict; {"down": 1} when the notary is not running; None if unreadable."""
    line = line.strip()
    if not line:
        return None
    try:
        d = json.loads(line)
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def tampers(s):
    """Refused writes since the notary started. Older notaries lack tamper_signed:
    then only the last event can show one."""
    if "tamper_signed" in s:
        return int(s["tamper_signed"]) + int(s.get("tamper_suppressed", 0))
    return int(s.get("tamper_suppressed", 0)) + (1 if s.get("last_event") == "TAMPER_ATTEMPT" else 0)


def assess(s, age):
    """Status (or None) and its age in seconds -> (level, reasons)."""
    if s is None or age is None or age > STALE_S:
        return WARN, ["no status from the Pi for %s" % ("ever" if age is None else "%.0f s" % age)]
    if s.get("down"):
        return WARN, ["odo-notary is not running (/dev/odo/status missing)"]
    level, why = OK, []
    if tampers(s):
        level = ALERT
        why.append("refused write signed: %d since the notary started" % tampers(s))
    if s.get("blocker"):
        level = max(level, WARN)
        why.append("BLOCKER suspected: feed A silent while the car moves")
    if s.get("scaled"):
        level = max(level, WARN)
        why.append("SCALED FEED: A/B ratio %.3f" % (s.get("ratio_ppm", 0) / 1e6))
    if s.get("in_gap"):
        level = max(level, WARN)
        why.append("sampler gap: heartbeat stale")
    if s.get("sampler_missed"):
        level = max(level, WARN)
        why.append("sampler missed %d samples" % s["sampler_missed"])
    return level, why


class Model:
    """Latest status, rates and an event list built from changes between polls."""

    def __init__(self, keep=10, clock=time.time):
        self.s, self.rx, self.keep, self.clock = None, None, keep, clock
        self.log, self.hist, self.connected = [], [], None

    def note(self, text, when=None):
        self.log.append((when if when is not None else self.clock(), text))
        del self.log[:-self.keep]

    def link(self, up, why=""):
        if up != self.connected:
            self.note("connected to the Pi" if up else "connection lost" + (": " + why if why else ""))
            self.connected = up

    def update(self, s, when=None):
        now = when if when is not None else self.clock()
        p = self.s
        if s.get("down"):
            if not (p and p.get("down")):
                self.note("odo-notary not running", now)
        elif p is None or p.get("down"):
            self.note("notary up: boot %s, head seq %s, %s events" % (s.get("boot"), s.get("seq"), s.get("events")), now)
        else:
            self._diff(p, s, now)
        if not s.get("down"):
            self.hist.append((now, s.get("km", 0.0), s.get("km_b", 0.0)))
            self.hist = [h for h in self.hist if now - h[0] <= 3.0]
        self.s, self.rx = s, now

    def _diff(self, p, s, now):
        if s.get("boot") != p.get("boot") or s.get("seq", 0) < p.get("seq", 0):
            self.note("notary restarted: boot %s, head seq %s" % (s.get("boot"), s.get("seq")), now)
            return
        n = s.get("events", 0) - p.get("events", 0)
        anchored = s.get("anchor") != p.get("anchor") and s.get("anchor", -1) >= 0
        if anchored:
            self.note("car signed ANCHORED: registry has seq %s" % s["anchor"], now)
            n -= 1  # that ANCHORED record is one of the new events
        if n > 0 and anchored:
            self.note("%d more event%s before it (head seq %s)" % (n, "" if n == 1 else "s", s.get("seq")), now)
        elif n > 0:
            self.note("%s (head seq %s)" % (s.get("last_event") if n == 1 else
                                            "%d events, last %s" % (n, s.get("last_event")), s.get("seq")), now)
        t = tampers(s) - tampers(p)
        if t > 0:
            self.note("refused write: +%d (signed %s, rate-limited %s)" %
                      (t, s.get("tamper_signed", "?"), s.get("tamper_suppressed", 0)), now)
        for key, on, off in (("blocker", "BLOCKER suspected", "blocker cleared"),
                             ("scaled", "SCALED FEED suspected", "scaled feed cleared"),
                             ("in_gap", "sampler gap", "sampler resumed")):
            if bool(s.get(key)) != bool(p.get(key)):
                self.note(on if s.get(key) else off, now)
        if s.get("sampler_missed", 0) > p.get("sampler_missed", 0):
            self.note("sampler missed +%d" % (s["sampler_missed"] - p.get("sampler_missed", 0)), now)

    def rates(self):
        """(m/s on A, m/s on B) over the last 3 s, or None."""
        if len(self.hist) < 2 or self.hist[-1][0] <= self.hist[0][0]:
            return None
        (t0, a0, b0), (t1, a1, b1) = self.hist[0], self.hist[-1]
        return (a1 - a0) * 1000 / (t1 - t0), (b1 - b0) * 1000 / (t1 - t0)


def frame(m, host, now=None):
    """The screen as a list of (text, level or None for plain)."""
    now = now if now is not None else m.clock()
    age = None if m.rx is None else now - m.rx
    level, why = assess(m.s, age)
    title = {OK: "NOTHING FLAGGED", WARN: "CHECK", ALERT: "TAMPER"}[level]
    out = [("Clockproof  %s  %s" % (host, time.strftime("%H:%M:%S", time.localtime(now))), None),
           (" %s " % title, level)]
    out += [("  " + w, level) for w in why] or [("  every rule quiet", OK)]
    out.append(("", None))
    s = m.s
    if s and not s.get("down"):
        r = m.rates()
        rate = "" if r is None else "   %.2f m/s" % r[0]
        rate_b = "" if r is None else "   %.2f m/s" % r[1]
        anchor = s.get("anchor", -1)
        out += [
            ("Odometer (A)   %10.3f km%s" % (s.get("km", 0), rate), None),
            ("Witness  (B)   %10.3f km%s" % (s.get("km_b", 0), rate_b), None),
            ("Blocker        %s" % ("SUSPECTED" if s.get("blocker") else "no"), WARN if s.get("blocker") else None),
            ("Scaled feed    %s   A/B ratio %s   model %s" % ("SUSPECTED" if s.get("scaled") else "no",
                                                             "%.3f" % (s["ratio_ppm"] / 1e6) if s.get("ratio_ppm")
                                                             else "-", s.get("model", "?")),
             WARN if s.get("scaled") else None),
            ("Refused writes %d signed, %d rate-limited (since notary start)" %
             (s.get("tamper_signed", 0), s.get("tamper_suppressed", 0)), ALERT if tampers(s) else None),
            ("", None),
            ("Chain head     seq %s   boot %s   %s events, last %s" %
             (s.get("seq"), s.get("boot"), s.get("events"), s.get("last_event") or "-"), None),
            ("               %s" % s.get("hash", "")[:32], None),
            ("Last anchor    %s" % ("seq %d, %d record%s since (from the car's ANCHORED record; the "
                                    "registry decides)" % (anchor, s.get("seq", 0) - anchor,
                                                          "" if s.get("seq", 0) - anchor == 1 else "s")
                                    if anchor >= 0 else "none signed yet"), None),
            ("", None),
            ("Sampler        pid %s   late max %.1f us   gap max %.1f us   missed %d" %
             (s.get("sampler_pid"), s.get("sampler_late_max_ns", 0) / 1e3, s.get("sampler_gap_max_ns", 0) / 1e3,
              s.get("sampler_missed", 0)), WARN if s.get("sampler_missed") or s.get("in_gap") else None),
            ("Notary         uid %s   abilities denied %s" % (s.get("notary_uid"), s.get("abilities_denied")), None),
        ]
        if "imu" in s:   # notary builds with the IMU thread
            q = s.get("motion_q15", -1)
            out.append(("IMU            %s   P(moving) %s   windows %s   FIFO resets %s   model %s" % (
                s["imu"], "%.3f" % (q / 32767) if q >= 0 else "n/a", s.get("imu_windows", 0),
                s.get("imu_resets", 0), s.get("motion_model", "?")), None))
    out += [("", None), ("Events seen (Mac time)", None)]
    out += [("  %s  %s" % (time.strftime("%H:%M:%S", time.localtime(t)), x), None) for t, x in m.log] or \
           [("  none yet", None)]
    return out


# ---- sources -------------------------------------------------------------------------

def ssh_source(host, interval, q, stop):
    cmd = ("while :; do cat /dev/odo/status 2>/dev/null || echo '{\"down\":1}'; sleep %d; done"
           % max(1, int(round(interval))))
    while not stop.is_set():
        try:
            p = subprocess.Popen(["ssh"] + SSH_OPTS + [host, cmd], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        except OSError as e:
            q.put(("link", False, str(e)))
            stop.wait(3)
            continue
        first = True
        for line in p.stdout:
            if stop.is_set():
                break
            s = parse(line)
            if s is not None:
                if first:
                    q.put(("link", True, ""))
                    first = False
                q.put(("status", s))
        p.kill()
        err = (p.stderr.read() or "").strip().splitlines()
        p.wait()
        if not stop.is_set():
            q.put(("link", False, err[-1] if err else "ssh exited"))
            stop.wait(3)


def replay_source(path, interval, q, stop):
    with open(path) as f:
        lines = [x for x in f if x.strip()]
    q.put(("link", True, ""))
    for line in lines:
        if stop.is_set():
            return
        s = parse(line)
        if s is not None:
            q.put(("status", s))
        stop.wait(interval)
    q.put(("end",))


def drain(q, m):
    ended = False
    while True:
        try:
            item = q.get_nowait()
        except queue.Empty:
            return ended
        if item[0] == "status":
            m.update(item[1])
        elif item[0] == "link":
            m.link(item[1], item[2])
        elif item[0] == "end":
            ended = True


# ---- output --------------------------------------------------------------------------

ANSI = {OK: "\033[32m", WARN: "\033[33m", ALERT: "\033[31m"}


def plain(lines, colour):
    return "\n".join((ANSI[lv] + t + "\033[0m") if (colour and lv is not None) else t for t, lv in lines)


def run_curses(m, q, host, stop, ended_ok):
    import curses

    def main(scr):
        curses.curs_set(0)
        scr.timeout(200)
        attr = {None: 0}
        if curses.has_colors():
            curses.use_default_colors()
            for lv, c in ((OK, curses.COLOR_GREEN), (WARN, curses.COLOR_YELLOW), (ALERT, curses.COLOR_RED)):
                curses.init_pair(lv + 1, c, -1)
                attr[lv] = curses.color_pair(lv + 1) | curses.A_BOLD
        else:
            attr.update({OK: 0, WARN: curses.A_BOLD, ALERT: curses.A_REVERSE})
        while True:
            ended = drain(q, m)
            scr.erase()
            h, w = scr.getmaxyx()
            lines = frame(m, host) + [("", None), ("q quits", None)]
            for i, (t, lv) in enumerate(lines[:h - 1]):
                a = attr.get(lv, 0)
                if i == 1:
                    a |= curses.A_REVERSE
                try:
                    scr.addnstr(i, 0, t, w - 1, a)
                except curses.error:
                    pass
            scr.refresh()
            if scr.getch() in (ord("q"), ord("Q")) or (ended and ended_ok):
                break

    try:
        curses.wrapper(main)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default=os.environ.get("CP_HOST", "qnxuser@qnxpi.local"))
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between reads (ssh: whole seconds)")
    ap.add_argument("--replay", help="JSON status lines to play back instead of the Pi")
    ap.add_argument("--once", action="store_true", help="print one frame and exit")
    ap.add_argument("--plain", action="store_true", help="no colour in --once output")
    a = ap.parse_args(argv)

    m, q, stop = Model(), queue.Queue(), threading.Event()
    src = (lambda: replay_source(a.replay, a.interval, q, stop)) if a.replay else \
        (lambda: ssh_source(a.host, a.interval, q, stop))
    label = os.path.basename(a.replay) if a.replay else a.host
    threading.Thread(target=src, daemon=True).start()

    if a.once or not sys.stdout.isatty():
        deadline = time.time() + 10
        while m.s is None and time.time() < deadline:
            drain(q, m)
            time.sleep(0.05)
        stop.set()
        print(plain(frame(m, label), colour=not a.plain and sys.stdout.isatty()))
        return 0 if m.s is not None else 1
    run_curses(m, q, label, stop, ended_ok=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
