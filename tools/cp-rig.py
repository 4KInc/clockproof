#!/usr/bin/env python3
"""Rig tests M1, M5, M7 and M9, run from the Mac. Each one is a single command that prompts
for what a person has to do (wave a magnet, flip the switch, pull the power), collects
the evidence from the Pi and writes a report with a PASS/FAIL per exit test.

    cp-rig.py m1 magnet            Hall A and B on GPIO 5/6: wave a magnet past each
    cp-rig.py m1 pico              Pico on GPIO 5/6: 1,000 pulses on both, then a ratio run
    cp-rig.py m5 [--trials 10] [--normal-min 10]
                                   blocker switch, wheel spinning: latency per flip, then
                                   normal running with no false alarm
    cp-rig.py m6 [--trials 10] [--hold 8] [--offmin 2]
                                   both Hall toggles cut, motor on: fires BLOCKER_SUSPECT{2}
                                   10/10 (coupling bumps are redone), then motor off with no
                                   false alarm, and the sampler timing with the IMU thread on.
                                   Needs the MPU-6050 wired (odo-imu probe clean)
    cp-rig.py m7 [--trials 10] [--registry IP]
                                   power pulls mid-spin: chain verifies, POWERLOSS each time,
                                   distance lost per pull
    cp-rig.py m9 [--runs 10] [--k 0.9,0.8,0.6] [--speeds 1250,600,200]
                                   Pico drives A = k x B at each (k, speed): SCALED_FEED within
                                   3 s of onset, distance not counted within one tick, then
                                   normal A=B running with no false alarm

Evidence (in results/rig/<test>-<time>/): the chain exported from the car, the
`odo-ticks -t` trace (sampler publish time and counters every 10 ms), the marks
placed at each prompt, and report.txt. Timings come from the Pi's own monotonic clock,
which stamps both the trace and every record; the Mac's clock is only used to pace
the prompts.

How each figure is derived (see the functions below; they are unit-tested in
tools/test_rig.py):
  M5 latency  = BLOCKER_SUSPECT's mono_ns - the first trace sample showing A at its final
                count. That sample comes up to one trace period plus one publish period
                (10 + 5 ms) after A's last tick, and the switch opened at or after that
                tick, so the figure can be below the true time from the flip by at most
                one tick period plus 15 ms. Both bounds are printed.
  M7 loss     = km in the last status read before the link dropped - km of the last
                record that survived (POWERLOSS points at it). Distance driven after that
                last status read (at most the poll interval) is not seen by either.

The stack must be running (cp-run.sh start), except for `m1` which needs the sampler only.
"""
import argparse
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import cpchain  # noqa: E402

SSH_OPTS = ["-o", "MACs=hmac-sha2-256", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5"]
CP = "/data/home/qnxuser/cp"
TRACE = "/tmp/cp-rig-trace.txt"
LATENCY_LIMIT_S = 2.5          # M5 exit test
SCALED_LIMIT_S = 3.0           # M9 exit test: SCALED_FEED within this of the scale onset
CKPT_M, CKPT_S = 100.0, 10.0   # notary defaults (cp_notary_cfg_default): a checkpoint every 100 m or 10 s
ALARMS = ("BLOCKER_SUSPECT", "SENSOR_MISMATCH", "SCALED_FEED")


# ---- terminal UI (live display only; report.txt stays plain ASCII) --------------------
# Colour is on only for an interactive terminal, and off under NO_COLOR or when piped,
# so redirected output and the saved report never carry escape codes.
_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None and os.environ.get("TERM") != "dumb"


def _c(code):
    return ("\033[%sm" % code) if _COLOR else ""


C = {k: _c(v) for k, v in dict(
    rst="0", b="1", dim="2", teal="38;5;44", cyan="38;5;51", grey="38;5;244",
    white="38;5;255", green="38;5;46", red="38;5;196", yel="38;5;226", org="38;5;208").items()}

_W = 68  # inner width of the boxes


def banner(title, subtitle=""):
    t = " %s " % title
    top = "═" * max(0, _W - len(t))
    print("\n" + C["teal"] + "╔═" + C["b"] + C["cyan"] + t + C["rst"] + C["teal"] + top + "╗" + C["rst"])
    if subtitle:
        pad = max(0, _W - len(subtitle))
        print(C["teal"] + "║ " + C["rst"] + C["grey"] + subtitle + C["rst"] + " " * pad + C["teal"] + "║" + C["rst"])
    print(C["teal"] + "╚" + "═" * (_W + 1) + "╝" + C["rst"])


def rule(text):
    t = " %s " % text.upper()
    print("\n" + C["teal"] + "── " + C["b"] + C["white"] + t.strip() + C["rst"]
          + C["teal"] + " " + "─" * max(0, _W - len(t)) + C["rst"])


def _bar(frac, width=40):
    f = max(0, min(width, int(round(frac * width))))
    return C["cyan"] + "█" * f + C["grey"] + "░" * (width - f) + C["rst"]


def paint(line):
    """Colour PASS/FAIL tokens for the live print; the stored report line stays raw."""
    if not _COLOR:
        return line
    out = line.replace("PASS", C["green"] + C["b"] + "PASS" + C["rst"])
    out = out.replace("FAIL", C["red"] + C["b"] + "FAIL" + C["rst"])
    return out


# ---- analysis (pure, tested) ----------------------------------------------------------

def parse_trace(lines):
    """odo-ticks -t and -m output -> (samples [(mono_ns, a, b, level)], marks [(mono_ns, label)])."""
    samples, marks = [], []
    for line in lines:
        p = line.split()
        if len(p) == 5 and p[0] == "T":
            samples.append((int(p[1]), int(p[2]), int(p[3]), int(p[4])))
        elif len(p) >= 3 and p[0] == "M":
            marks.append((int(p[1]), " ".join(p[2:])))
    samples.sort()
    return samples, marks


def first_at(samples, a_count, after=0):
    """First trace sample (after `after`) whose A count has reached a_count."""
    for s in samples:
        if s[0] >= after and s[1] >= a_count:
            return s
    return None


def window(marks, start_label, end_label):
    t0 = next((t for t, l in marks if l == start_label), None)
    t1 = next((t for t, l in marks if l == end_label), None)
    return t0, t1


def tick_period_ns(samples, t0, t1, ch=1):
    """Mean interval between ticks of channel ch (1 = A, 2 = B) over [t0, t1]; None if none."""
    pts = [s for s in samples if t0 <= s[0] <= t1]
    if len(pts) < 2 or pts[-1][ch] == pts[0][ch]:
        return None
    return (pts[-1][0] - pts[0][0]) / (pts[-1][ch] - pts[0][ch])


def m5_trials(recs, samples, marks, trials):
    """Per trial: the first BLOCKER_SUSPECT (source AB) after 'trial N open', timed against A's
    last tick. Trial N's window runs from its open mark to the next trial's open mark."""
    out = []
    opens = [next((t for t, l in marks if l == "trial %d open" % i), None) for i in range(1, trials + 1)]
    normal = next((t for t, l in marks if l == "normal start"), None)
    # a trial ends at the next trial's open mark that exists (a missing mark must not end it early
    # or leave it unbounded), else at the normal-running start, else never
    ends = [next((t for t in opens[i + 1:] if t is not None), normal if normal is not None else float("inf"))
            for i in range(trials)]
    for i, (t0, t1) in enumerate(zip(opens, ends), 1):
        r = {"trial": i, "ok": False, "a_period_ms": None}
        out.append(r)
        if t0 is None:
            r["why"] = "no open mark"
            continue
        sus = [x for x in recs if x["name"] == "BLOCKER_SUSPECT" and x["aux"] == 1 and t0 <= x["mono_ns"] < t1]
        per = tick_period_ns(samples, t0 - 2_000_000_000, t0)   # A's tick period over the 2 s before the flip
        r["a_period_ms"] = per / 1e6 if per else None
        if not sus:
            r["why"] = "no BLOCKER_SUSPECT"
            continue
        x = sus[0]
        seen = first_at(samples, x["ticks_a"], after=0)
        if seen is None:
            r["why"] = "A's final count not in the trace"
            continue
        r["latency_s"] = (x["mono_ns"] - seen[0]) / 1e9
        r["b_ticks"] = x["ticks_b"] - seen[2]
        r["mm_not_counted"] = x["aux2"]
        r["seq"] = x["seq"]
        clear = [c for c in recs if c["name"] == "BLOCKER_CLEAR" and c["mono_ns"] > x["mono_ns"] and c["mono_ns"] < t1]
        r["clear_mm"] = clear[0]["aux2"] if clear else None
        r["ok"] = r["latency_s"] <= LATENCY_LIMIT_S
        if not r["ok"]:
            r["why"] = "later than %.1f s" % LATENCY_LIMIT_S
    return out


def m5_normal(recs, samples, marks):
    t0, t1 = window(marks, "normal start", "normal end")
    if t0 is None or t1 is None:
        return None
    alarms = [x for x in recs if x["name"] in ALARMS and t0 <= x["mono_ns"] <= t1]
    pts = [s for s in samples if t0 <= s[0] <= t1]
    da = pts[-1][1] - pts[0][1] if pts else 0
    db = pts[-1][2] - pts[0][2] if pts else 0
    return {"secs": (t1 - t0) / 1e9, "alarms": [(x["seq"], x["name"]) for x in alarms],
            "ticks_a": da, "ticks_b": db, "ok": not alarms and db > 0}


MOTION_ON_Q15 = round(0.9 * 32767)   # notary imu_on_q15 (cp_notary_cfg_default): P(moving) >= 0.9


def m6_trials(recs, samples, marks, attempts):
    """Per attempt: the first BLOCKER_SUSPECT{2} (aux 2 = A and B stopped, IMU moving) after
    'trial N open', timed from the both-silent onset (the later of A's and B's last tick in the
    trace). An attempt's window runs to the next attempt's open mark, else to the motor-off leg."""
    out = []
    opens = [next((t for t, l in marks if l == "trial %d open" % i), None) for i in range(1, attempts + 1)]
    offstart = next((t for t, l in marks if l == "motoroff start"), None)
    ends = [next((t for t in opens[i + 1:] if t is not None),
                 offstart if offstart is not None else float("inf")) for i in range(attempts)]
    for i, (t0, t1) in enumerate(zip(opens, ends), 1):
        r = {"trial": i, "ok": False}
        out.append(r)
        if t0 is None:
            r["why"] = "no open mark"
            continue
        sus = [x for x in recs if x["name"] == "BLOCKER_SUSPECT" and x["aux"] == 2 and t0 <= x["mono_ns"] < t1]
        if not sus:
            r["why"] = "no {2} fire"
            continue
        x = sus[0]
        r["seq"] = x["seq"]
        sa = first_at(samples, x["ticks_a"])
        sb = next((s for s in samples if s[2] >= x["ticks_b"]), None)
        if sa is None or sb is None:
            r["why"] = "channel final count not in the trace"
            continue
        r["latency_s"] = (x["mono_ns"] - max(sa[0], sb[0])) / 1e9
        r["ok"] = True
    return out


def m6_motoroff(recs, marks):
    """No BLOCKER_SUSPECT{2} between the motor-off marks -> no false alarm."""
    t0, t1 = window(marks, "motoroff start", "motoroff end")
    if t0 is None or t1 is None:
        return None
    fires = [x for x in recs if x["name"] == "BLOCKER_SUSPECT" and x["aux"] == 2 and t0 <= x["mono_ns"] <= t1]
    return {"secs": (t1 - t0) / 1e9, "fires": [x["seq"] for x in fires], "ok": not fires}


def status_mm(s):
    """Odometer in mm from a status line: exact "mm" (newer notary), else km (1 m resolution)."""
    return s["mm"] if "mm" in s else s["km"] * 1e6


def m7_check(recs, last_status, powerloss_before, speed_mps, poll_s):
    """After one pull: the chain verified (recs), one more POWERLOSS than before, nothing the
    car reported before the pull is missing, and the distance lost."""
    pl = [x for x in recs if x["name"] == "POWERLOSS"]
    r = {"powerloss": len(pl) - powerloss_before, "ok": False}
    if r["powerloss"] != 1:
        r["why"] = "expected exactly 1 new POWERLOSS, found %d" % r["powerloss"]
        return r
    p = pl[-1]   # status "seq" is the last record appended, and append returns only after fsync
    r["powerloss_seq"] = p["seq"]
    r["durable_seq"] = p["aux2"]
    r["reported_seq"] = last_status["seq"]
    durable = next((x for x in recs if x["seq"] == p["aux2"]), None)
    if durable is None:
        r["why"] = "POWERLOSS says seq %d was the last durable record, but the chain has no seq %d" % (
            p["aux2"], p["aux2"])
        return r
    r["loss_m"] = (status_mm(last_status) - durable["dist_mm"]) / 1000.0
    r["allowed_m"] = min(CKPT_M, speed_mps * CKPT_S) + speed_mps * poll_s
    r["speed_mps"] = speed_mps
    if p["aux2"] < last_status["seq"]:
        r["why"] = "records up to seq %d were reported but only %d survived" % (last_status["seq"], p["aux2"])
    elif r["loss_m"] > r["allowed_m"] + 1e-6:
        r["why"] = "lost %.3f m, more than one checkpoint interval (%.3f m)" % (r["loss_m"], r["allowed_m"])
    else:
        r["ok"] = True
    return r


def parse_pico_plan(stdout):
    """The scaled segment of a Pico `ratio(scaled(...))` run, from its PLAN output.

    PLAN lines are 'PLAN <seg> <secs> <hz_b> <k> <n_b> <n_a> <b0> <a0> ...'. The scaled
    segment is the one with k < 1. Returns {b0, n_b, n_a, k, hz_b} or None.
    b0 is B's cumulative count at the segment's start (within this run), so the onset is
    the trace sample where B has advanced b0 ticks past the run's start.
    """
    for line in stdout.splitlines():
        p = line.split()
        if len(p) >= 9 and p[0] == "PLAN" and p[1].isdigit():
            k = float(p[4])
            if k < 1.0:
                return {"hz_b": float(p[2]), "k": k, "n_b": int(p[5]), "n_a": int(p[6]), "b0": int(p[7])}
    return None


def first_at_b(samples, b_count, after=0):
    """First trace sample (at or after `after`) whose B count has reached b_count."""
    for s in samples:
        if s[0] >= after and s[2] >= b_count:
            return s
    return None


def m9_episodes(recs, samples, marks, um_per_tick):
    """Per scaled-feed episode: time SCALED_FEED from the scale onset (Pi clock) and compare
    the distance not counted to the Pico's own (n_b - n_a) count.

    Each episode is bracketed by two marks (placed by m9()):
      'ep <id> start b0=<> nb=<> na=<>'   at the moment the Pico run is launched
      'ep <id> end'                       when the run returns
    The onset is derived from the trace, not the mark: the first sample after the start
    where B has advanced b0 ticks (the scaled segment's start). Latency is SCALED_FEED's
    record time minus that onset. 'not counted' = SCALED_FEED_CLEAR's signed mm; the Pico's
    own figure is (n_b - n_a) ticks, and the two must agree within one tick.
    """
    tick_mm = um_per_tick / 1000.0
    starts = [(t, l) for t, l in marks if l.startswith("ep ") and " start " in (" " + l + " ")]
    out = []
    for n, (t0, label) in enumerate(starts):
        p = label.split()
        eid = p[1]
        kv = dict(x.split("=", 1) for x in p if "=" in x)
        b0, nb, na = int(kv["b0"]), int(kv["nb"]), int(kv["na"])
        t1 = next((t for t, l in marks if l == "ep %s end" % eid), None)
        if t1 is None:
            t1 = starts[n + 1][0] if n + 1 < len(starts) else float("inf")
        r = {"id": eid, "ok": False, "expected_mm": (nb - na) * tick_mm}
        out.append(r)
        base = first_at_b(samples, 1, after=t0) or next((s for s in samples if s[0] >= t0), None)
        onset = first_at_b(samples, (base[2] if base else 0) + b0, after=t0) if base else None
        if onset is None or onset[0] >= t1:
            r["why"] = "scale onset not in the trace"
            continue
        r["onset_ns"] = onset[0]
        sf = [x for x in recs if x["name"] == "SCALED_FEED" and onset[0] <= x["mono_ns"] < t1]
        if not sf:
            r["why"] = "no SCALED_FEED"
            continue
        x = sf[0]
        r["seq"] = x["seq"]
        r["latency_s"] = (x["mono_ns"] - onset[0]) / 1e9
        r["ratio"] = x["aux"] / 1e6
        clear = [c for c in recs if c["name"] == "SCALED_FEED_CLEAR" and x["mono_ns"] <= c["mono_ns"] < t1]
        if not clear:
            r["why"] = "episode did not close (no SCALED_FEED_CLEAR)"
            continue
        r["not_counted_mm"] = clear[0]["aux2"]
        r["err_mm"] = r["not_counted_mm"] - r["expected_mm"]
        within = abs(r["err_mm"]) <= tick_mm + 1e-6
        r["ok"] = r["latency_s"] <= SCALED_LIMIT_S and within
        if r["latency_s"] > SCALED_LIMIT_S:
            r["why"] = "later than %.1f s" % SCALED_LIMIT_S
        elif not within:
            r["why"] = "not-counted off by %.1f mm (> one tick %.1f mm)" % (r["err_mm"], tick_mm)
    return out


# ---- the Pi -----------------------------------------------------------------------------

class Pi:
    def __init__(self, host):
        self.host = host

    def run(self, cmd, check=True, binary=False, timeout=60):
        # stdin from /dev/null: otherwise ssh reads what the person types at the prompts
        p = subprocess.run(["ssh"] + SSH_OPTS + [self.host, cmd], capture_output=True, timeout=timeout,
                           text=not binary, stdin=subprocess.DEVNULL)
        if check and p.returncode:
            raise RuntimeError("on the Pi: %s\n%s" % (cmd, p.stderr))
        return p.stdout

    def up(self):
        try:
            return subprocess.run(["ssh"] + SSH_OPTS + [self.host, "true"], capture_output=True,
                                  timeout=10, stdin=subprocess.DEVNULL).returncode == 0
        except subprocess.TimeoutExpired:
            return False

    def status(self):
        try:
            return json.loads(self.run("cat /dev/odo/status", timeout=10))
        except Exception:
            return None

    def chain(self):
        return self.run("cat /dev/odo/chain", binary=True)

    def trace_start(self):
        # >> (O_APPEND) for both the trace and the marks: with > the trace writes at its own
        # offset and overwrites the marks
        self.run("slay -f odo-ticks 2>/dev/null; rm -f %s; nohup %s/odo-ticks -t 10 >>%s 2>&1 </dev/null &"
                 % (TRACE, CP, TRACE), check=False)
        time.sleep(1)

    def mark(self, label):
        self.run("%s/odo-ticks -m '%s' >>%s" % (CP, label, TRACE))

    def trace_stop(self):
        self.run("slay -f odo-ticks 2>/dev/null", check=False)
        return self.run("cat %s" % TRACE)

    def sampler_running(self):
        # not pidin: run as qnxuser it lists only qnxuser's own processes
        return ", running (" in self.run("%s/odo-ticks" % CP, check=False)


def ask(msg):
    print("\n" + C["org"] + C["b"] + " ▶ " + C["rst"] + C["white"] + msg + C["rst"])
    input(C["cyan"] + "   press " + C["b"] + "Enter" + C["rst"] + C["cyan"] + " when done " + C["rst"])


def countdown(secs, what):
    end = time.time() + secs
    while time.time() < end:
        left = int(end - time.time()) + 1
        frac = 1.0 - (end - time.time()) / secs if secs else 1.0
        print("\r   " + C["teal"] + what + C["rst"] + "  " + _bar(frac) + "  "
              + C["white"] + "%3d s" % left + C["rst"] + " ", end="", flush=True)
        time.sleep(1)
    print("\r   " + C["teal"] + what + C["rst"] + "  " + _bar(1.0) + "  "
          + C["green"] + C["b"] + "done " + C["rst"] + " " * 6)


class Report:
    def __init__(self, test):
        self.dir = os.path.join(REPO, "results", "rig", "%s-%s" % (test, time.strftime("%Y%m%d-%H%M%S")))
        os.makedirs(self.dir, exist_ok=True)
        self.lines = []

    def __call__(self, line=""):
        print(paint(line))
        self.lines.append(line)

    def save(self, name, data):
        mode = "wb" if isinstance(data, bytes) else "w"
        with open(os.path.join(self.dir, name), mode) as f:
            f.write(data)

    def close(self):
        self.save("report.txt", "\n".join(self.lines) + "\n")
        print("\nreport and evidence: %s" % os.path.relpath(self.dir, REPO))


def parse_diff(out):
    """odo-ticks -d output -> (ticks_a, ticks_b, missed, restarted). A sampler restart since
    the snapshot is printed as a WARNING line before the counts; the counts are then not
    a difference of one run, so the caller fails the check."""
    lines = out.splitlines()
    restarted = any(l.startswith("WARNING: the sampler restarted") for l in lines)
    counts = next((l for l in lines if l.startswith("ticks_a=")), None)
    if counts is None:
        raise RuntimeError("odo-ticks -d printed no counts:\n" + out)
    f = dict(kv.split("=", 1) for kv in counts.split()[:5])
    return int(f["ticks_a"]), int(f["ticks_b"]), int(f["missed"]), restarted


def snapshot_diff(pi):
    out = pi.run("%s/odo-ticks -d /tmp/cp-rig.snap" % CP)
    return parse_diff(out) + (out,)


# ---- M1 ---------------------------------------------------------------------------------

def m1(pi, a):
    rep = Report("m1-" + a.part)
    if not pi.sampler_running():
        sys.exit("odo-sampler is not running: sudo sh cp/cp-run.sh start <mac-ip> first")
    rep("M1 %s, %s" % (a.part, time.strftime("%Y-%m-%d %H:%M:%S")))
    ok = True
    if a.part == "magnet":
        for ch, gpio in (("A", 5), ("B", 6)):
            pi.run("%s/odo-ticks -s /tmp/cp-rig.snap" % CP)
            ask("Wave a magnet past Hall %s (GPIO %d) about 10 times, keeping it away from the other sensor" % (ch, gpio))
            ta, tb, missed, restarted, out = snapshot_diff(pi)
            mine, other = (ta, tb) if ch == "A" else (tb, ta)
            good = mine > 0 and not restarted
            ok &= good
            rep("Hall %s: %s counted %d, the other channel %d, missed samples %d -> %s" %
                (ch, ch, mine, other, missed, "PASS" if good else
                 "FAIL (the sampler restarted during the check)" if restarted else "FAIL (no ticks)"))
            if other:
                rep("  note: the other sensor counted too; move the sensors apart or wave closer to one")
    else:
        mp = os.environ.get("MPREMOTE", os.path.join(REPO, ".venv", "bin", "mpremote"))
        subprocess.run([mp, "cp", os.path.join(REPO, "pico", "pulsegen.py"), ":pulsegen.py"], check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        runs = [("go(1000, 1000, both=True)", 1000, 1000, "1,000 pulses on both channels"),
                ("ratio(scaled(0.8, hz=1000, before=1, during=2, after=1))", 3600, 4000,
                 "ratio mode, A = 0.8 x B for 2 s (first run of ratio() on the board)")]
        for call, want_a, want_b, what in runs:
            pi.run("%s/odo-ticks -s /tmp/cp-rig.snap" % CP)
            p = subprocess.run([mp, "exec", "import pulsegen as p; from pulsegen import *; p.%s" % call],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL)
            time.sleep(0.5)
            ta, tb, missed, restarted, out = snapshot_diff(pi)
            good = p.returncode == 0 and ta == want_a and tb == want_b and missed == 0 and not restarted
            ok &= good
            rep("%s: Pico planned A %d, B %d; Pi counted A %d, B %d, missed %d -> %s" %
                (what, want_a, want_b, ta, tb, missed, "PASS" if good else
                 "FAIL (the sampler restarted during the run)" if restarted else "FAIL"))
            rep("  pico: " + " | ".join(l for l in p.stdout.splitlines() if l.startswith(("DONE", "START", "PLAN total"))))
            if p.returncode:
                rep("  pico error: " + p.stderr.strip().splitlines()[-1] if p.stderr.strip() else "  pico exit %d" % p.returncode)
    rep("M1 %s: %s" % (a.part, "PASSED" if ok else "FAILED"))
    rep.close()
    return 0 if ok else 1


# ---- M5 ---------------------------------------------------------------------------------

def m5(pi, a):
    rep = Report("m5")
    if not pi.status():
        sys.exit("no /dev/odo/status: start the stack first (cp-run.sh start)")
    banner("M5 · BLOCKER SWITCH", "wheel spinning, blocker switch closed (A counting) — %d trials" % a.trials)
    pi.trace_start()
    for i in range(1, a.trials + 1):
        rule("trial %d of %d" % (i, a.trials))
        ask("Flip the blocker switch OFF (open: A stops), with the wheel spinning")
        pi.mark("trial %d open" % i)
        countdown(a.hold, "hold it open")
        ask("Flip the blocker switch back ON (closed)")
        pi.mark("trial %d close" % i)
        countdown(a.settle, "settling")
    rule("normal running (no false alarm)")
    ask("Switch ON, wheel spinning; %d minutes with no false alarm. Ready?" % a.normal_min)
    pi.mark("normal start")
    countdown(a.normal_min * 60, "normal running")
    pi.mark("normal end")
    trace = pi.trace_stop()
    data = pi.chain()
    rep.save("trace.txt", trace)
    rep.save("chain.bin", data)
    recs, warns, _ = cpchain.verify_export(data)
    samples, marks = parse_trace(trace.splitlines())

    rep("M5 blocker switch on the rig, %s; chain %d records, verifies" % (time.strftime("%Y-%m-%d %H:%M:%S"), len(recs)))
    rep("Latency = BLOCKER_SUSPECT time - first trace sample at A's final count (Pi clock).")
    rep("%-6s %-10s %-14s %-11s %-12s %-12s %s" % ("trial", "seq", "latency s", "A tick ms", "B ticks", "mm (record)", "result"))
    res = m5_trials(recs, samples, marks, a.trials)
    for r in res:
        rep("%-6d %-10s %-14s %-11s %-12s %-12s %s" % (
            r["trial"], r.get("seq", "-"),
            "%.3f" % r["latency_s"] if "latency_s" in r else "-",
            "%.1f" % r["a_period_ms"] if r.get("a_period_ms") else "-",
            r.get("b_ticks", "-"), r.get("mm_not_counted", "-"),
            "PASS" if r["ok"] else "FAIL: " + r.get("why", "")))
    lat = [r["latency_s"] for r in res if "latency_s" in r]
    if lat:
        per = max((r["a_period_ms"] or 0) for r in res)
        rep("Latency from A's last tick: %.3f to %.3f s. From the flip itself: up to that, and at most "
            "one A tick (%.1f ms here) + 15 ms less." % (min(lat), max(lat), per))
    nm = m5_normal(recs, samples, marks)
    if not nm:
        rep("Normal running: no start/end marks in the trace -> FAIL")
    else:
        rep("Normal running: %.0f s, A %d ticks, B %d ticks; alarms: %s -> %s" % (
            nm["secs"], nm["ticks_a"], nm["ticks_b"], nm["alarms"] or "none",
            "PASS" if nm["ok"] else "FAIL" + (" (wheel not turning)" if not nm["ticks_b"] else "")))
    passed = sum(r["ok"] for r in res)
    ok = passed == a.trials and nm and nm["ok"]
    rep("M5: %d/%d trials within %.1f s; %s" % (passed, a.trials, LATENCY_LIMIT_S, "PASSED" if ok else "FAILED"))
    for w in warns:
        rep("note: " + w)
    rep.close()
    return 0 if ok else 1


# ---- M6 ---------------------------------------------------------------------------------

def watch_hold(pi, secs, poll=0.4):
    """Poll status while both feeds are held off: (fired, motion_low_water). Stops early on fire.
    motion_q15 < 0 (a sampling dropout) is skipped, matching the notary rule."""
    end = time.time() + secs
    mlo = 32767
    fired = False
    while time.time() < end:
        s = pi.status()
        if s:
            m = s.get("motion_q15", -1)
            if m >= 0:
                mlo = min(mlo, m)
            if s.get("blocker") == 1:
                fired = True
                break
        time.sleep(poll)
    return fired, mlo


def wait_clear(pi, secs, poll=0.4):
    """After a feed resumes, wait for the blocker to clear before the next trial."""
    end = time.time() + secs
    while time.time() < end:
        s = pi.status()
        if s and s.get("blocker") == 0:
            return True
        time.sleep(poll)
    return False


def m6(pi, a):
    rep = Report("m6")
    s0 = pi.status()
    if not s0:
        sys.exit("no /dev/odo/status: start the stack with the IMU (cp-run.sh start)")
    if s0.get("imu") != "ok":
        sys.exit("IMU not ready (imu=%r): reseat/probe the MPU until `odo-imu probe` is clean, then rerun"
                 % s0.get("imu"))
    print("M6: wheel spinning, BOTH toggles ON, MPU clamped flush to the motor can.")
    print("Checking the motor buzz reaches the IMU (want motion >= %d = P 0.9)..." % MOTION_ON_Q15)
    base = []
    for _ in range(6):
        s = pi.status()
        base.append(s.get("motion_q15", -1) if s else -1)
        print("\r    motion %-6s " % base[-1], end="", flush=True)
        time.sleep(1)
    print()
    if max(base) < MOTION_ON_Q15:
        print("  WARNING: motion peaked at %d (< %d). Re-dial the MPU to its sweet spot first."
              % (max(base), MOTION_ON_Q15))
        if input("  continue anyway? [y/N] ").strip().lower() != "y":
            sys.exit("re-mount the MPU, then rerun m6")
    pi.trace_start()
    good = 0
    attempts = 0
    live = []
    maxa = a.trials * 3
    while good < a.trials and attempts < maxa:
        attempts += 1
        n = attempts
        ask("Trial %d (need %d good, have %d): flip BOTH toggles OFF - A and B both stop - wheel spinning"
            % (n, a.trials, good))
        pi.mark("trial %d open" % n)
        fired, mlo = watch_hold(pi, a.hold)
        ask("Flip BOTH toggles back ON")
        pi.mark("trial %d close" % n)
        bumped = (not fired) and (mlo < MOTION_ON_Q15)
        live.append({"n": n, "fired": fired, "mlo": mlo, "bumped": bumped})
        if fired:
            good += 1
            print("   -> fired (%d/%d good); motion low-water %d" % (good, a.trials, mlo))
        elif bumped:
            print("   -> motion dipped to %d (coupling bump): does NOT count, redo" % mlo)
        else:
            print("   -> NO FIRE with motion at %d: a real miss (counts against %d/%d)"
                  % (mlo, good, a.trials))
        wait_clear(pi, 8)
        countdown(a.settle, "settling")
    ask("Now turn the MOTOR OFF (wheel stops); leave both toggles ON. Ready for the %d-min no-false-alarm leg?"
        % a.offmin)
    pi.mark("motoroff start")
    offmax = 0
    end = time.time() + a.offmin * 60
    while time.time() < end:
        s = pi.status()
        if s and s.get("motion_q15", -1) >= 0:
            offmax = max(offmax, s["motion_q15"])
        print("\r    motor off: %4d s left, max motion %d " % (int(end - time.time()), offmax), end="", flush=True)
        time.sleep(2)
    print()
    pi.mark("motoroff end")
    sT = pi.status() or {}
    trace = pi.trace_stop()
    data = pi.chain()
    rep.save("trace.txt", trace)
    rep.save("chain.bin", data)
    recs, warns, _ = cpchain.verify_export(data)
    samples, marks = parse_trace(trace.splitlines())
    res = m6_trials(recs, samples, marks, attempts)
    for r in res:
        lv = next((x for x in live if x["n"] == r["trial"]), None)
        if lv:
            r["mlo"] = lv["mlo"]
            r["bumped"] = lv["bumped"]

    rep("M6 IMU both-feeds rule on the rig, %s; chain %d records, verifies"
        % (time.strftime("%Y-%m-%d %H:%M:%S"), len(recs)))
    rep("Fire = BLOCKER_SUSPECT{2} (A and B stopped, IMU moving). Latency = its time - the both-silent")
    rep("onset (the later of A's and B's last tick in the trace), Pi clock. Bumped = coupling lost, redone.")
    rep("%-6s %-8s %-11s %-11s %s" % ("trial", "seq", "latency s", "motion lo", "result"))
    for r in res:
        lat = "%.2f" % r["latency_s"] if "latency_s" in r else "-"
        res_s = ("PASS (fired)" if r["ok"]
                 else "bumped, redone" if r.get("bumped")
                 else "FAIL: " + r.get("why", ""))
        rep("%-6d %-8s %-11s %-11s %s" % (r["trial"], r.get("seq", "-"), lat, r.get("mlo", "-"), res_s))
    fires = [r for r in res if r["ok"]]
    if fires:
        lats = [r["latency_s"] for r in fires]
        rep("Fires: %d; latency %.2f-%.2f s (the rule's 5 s silence window plus detection granularity)."
            % (len(fires), min(lats), max(lats)))

    off = m6_motoroff(recs, marks)
    if not off:
        rep("Motor-off leg: no marks in the trace -> FAIL")
    else:
        rep("Motor-off no-false-alarm: %.0f s, max motion %d (< %d), {2} fires %s -> %s"
            % (off["secs"], offmax, MOTION_ON_Q15, off["fires"] or "none",
               "PASS" if off["ok"] else "FAIL"))

    miss = sT.get("sampler_missed")
    timing_ok = miss == 0
    rep("Sampler with the IMU thread running: missed %s, late_max %s ns, gap_max %s ns -> %s"
        % (miss, sT.get("sampler_late_max_ns"), sT.get("sampler_gap_max_ns"),
           "PASS" if timing_ok else "FAIL"))

    ok = len(fires) >= a.trials and off and off["ok"] and timing_ok
    rep("M6: %d/%d {2} fires; motor-off %s; sampler %s -> %s"
        % (len(fires), a.trials, "clean" if (off and off["ok"]) else "FALSE ALARM",
           "missed 0" if timing_ok else "missed %s" % miss, "PASSED" if ok else "FAILED"))
    for w in warns:
        rep("note: " + w)
    rep.close()
    return 0 if ok else 1


# ---- M7 ---------------------------------------------------------------------------------

def watch_until_down(pi, poll_s):
    """Poll status until the link drops; returns (last status, speed m/s from the last 5 s)."""
    p = subprocess.Popen(["ssh"] + SSH_OPTS + [pi.host, "while :; do cat /dev/odo/status; sleep %g; done" % poll_s],
                         stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
    hist = []
    for line in p.stdout:
        try:
            s = json.loads(line)
        except ValueError:
            continue
        hist.append((time.time(), s))
        hist = hist[-200:]
        print("\r    seq %s  %.3f km  (pull the power now)  " % (s.get("seq"), s.get("km", 0)), end="", flush=True)
    p.wait()
    print()
    if not hist:
        return None, 0.0
    t1, last = hist[-1]
    old = [h for h in hist if h[0] <= t1 - 5] or hist[:1]
    t0, s0 = old[-1]
    speed = (status_mm(last) - status_mm(s0)) / 1000.0 / (t1 - t0) if t1 > t0 else 0.0
    return last, speed


def m7(pi, a):
    rep = Report("m7")
    if not pi.status():
        sys.exit("no /dev/odo/status: start the stack first (cp-run.sh start)")
    recs, _, _ = cpchain.verify_export(pi.chain())
    banner("M7 · POWER PULLS", "wheel spinning, pull the USB-C power mid-spin — %d pulls" % a.trials)
    rep("M7 power pulls, %s; chain at start %d records" % (time.strftime("%Y-%m-%d %H:%M:%S"), len(recs)))
    rep("%-6s %-9s %-9s %-11s %-10s %-11s %-9s %s" % ("pull", "reported", "durable", "POWERLOSS", "loss m",
                                                       "allowed m", "speed", "result"))
    oks = 0
    for i in range(1, a.trials + 1):
        before = sum(1 for x in recs if x["name"] == "POWERLOSS")
        rule("pull %d of %d" % (i, a.trials))
        print(C["white"] + "   wheel spinning; pull the Pi's USB-C power while the counter runs." + C["rst"])
        last, speed = watch_until_down(pi, a.poll)
        ask("Power is off. Plug it back in")
        t = time.time()
        while not pi.up():
            if time.time() - t > 300:
                sys.exit("the Pi did not come back within 300 s")
            time.sleep(3)
        if getattr(a, "device_id", None):
            # resume by device-ID hash (the chain was created/resumed without a VIN)
            idenv, idarg = "DEVICE_ID=%s " % a.device_id, ""
        else:
            idenv, idarg = "", " " + a.vin
        pi.run("sudo -n sh -c '%sUPLINK_INTERVAL=10 sh %s/cp-run.sh start %s%s >/tmp/cp-start.log 2>&1 </dev/null &'"
               % (idenv, CP, a.registry, idarg))
        t_up = time.time()
        while not pi.status() and time.time() - t_up < 120:
            time.sleep(1)
        if not pi.status():
            rep("%-6d the notary gave no status within 120 s of the Pi coming back -> FAIL "
                "(see /data/var/log/cp-notary.log)" % i)
            continue
        data = pi.chain()
        rep.save("chain-after-pull-%d.bin" % i, data)
        try:
            recs, _, _ = cpchain.verify_export(data)
        except cpchain.ChainError as e:
            rep("%-6d chain does NOT verify: %s -> FAIL" % (i, e))
            continue
        r = m7_check(recs, last, before, speed, a.poll) if last else {"ok": False, "why": "no status before the pull"}
        oks += r["ok"]
        rep("%-6d %-9s %-9s %-11s %-10s %-11s %-9s %s" % (
            i, r.get("reported_seq", "-"), r.get("durable_seq", "-"), r.get("powerloss_seq", "-"),
            "%.3f" % r["loss_m"] if "loss_m" in r else "-", "%.3f" % r["allowed_m"] if "allowed_m" in r else "-",
            "%.2f" % speed, "PASS (verifies)" if r["ok"] else "FAIL: " + r.get("why", "")))
        print("    back up %.0f s after power returned" % (time.time() - t))
    rep("Allowed loss = one checkpoint interval (min of %g m and %g s at the speed) + the status poll (%g s)."
        % (CKPT_M, CKPT_S, a.poll))
    rep("M7: %d/%d pulls passed; %s" % (oks, a.trials, "PASSED" if oks == a.trials else "FAILED"))
    rep.close()
    return 0 if oks == a.trials else 1


# ---- M9 ---------------------------------------------------------------------------------

def um_per_tick_of(recs):
    """Calibration from GENESIS (aux2 = um per tick); the format default if absent."""
    g = next((x for x in recs if x["name"] == "GENESIS"), None)
    return g["aux2"] if g and g.get("aux2") else 5000


def m9(pi, a):
    rep = Report("m9")
    if not pi.status():
        sys.exit("no /dev/odo/status: start the stack first (cp-run.sh start)")
    recs0, _, _ = cpchain.verify_export(pi.chain())
    upt = um_per_tick_of(recs0)
    ks = [float(x) for x in a.k.split(",")]
    speeds = [int(x) for x in a.speeds.split(",")]
    mp = os.environ.get("MPREMOTE", os.path.join(REPO, ".venv", "bin", "mpremote"))
    print("M9: the wheel is driven by the Pico (A on GP15, B on GP14 -> GPIO 5/6); no one needs to touch it.")
    subprocess.run([mp, "cp", os.path.join(REPO, "pico", "pulsegen.py"), ":pulsegen.py"], check=True,
                   capture_output=True, stdin=subprocess.DEVNULL)
    pi.trace_start()

    def pico(call):
        return subprocess.run([mp, "exec", "import pulsegen as p; from pulsegen import *; p.%s" % call],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)

    settings = [(k, hz) for k in ks for hz in speeds]
    total = len(settings) * a.runs
    done = 0
    for k, hz in settings:
        for run in range(1, a.runs + 1):
            done += 1
            eid = "k%g_hz%d_%d" % (k, hz, run)
            nb = round(a.during * hz)
            na = round(k * nb)
            b0 = round(a.before * hz)   # B's count when the scaled segment starts (healthy `before`)
            print("\r  episode %d/%d: k=%g hz=%d #%d  " % (done, total, k, hz, run), end="", flush=True)
            pi.mark("ep %s start b0=%d nb=%d na=%d" % (eid, b0, nb, na))
            p = pico("ratio(scaled(%g, hz=%d, before=%g, during=%g, after=%g))"
                     % (k, hz, a.before, a.during, a.after))
            pi.mark("ep %s end" % eid)
            if p.returncode:
                rep("episode %s: PICO ERROR: %s" % (eid, (p.stderr.strip().splitlines() or ["exit %d" % p.returncode])[-1]))
                continue
            seg = parse_pico_plan(p.stdout)
            if seg and (seg["n_b"] != nb or seg["n_a"] != na):
                rep("note %s: Pico planned n_b=%d n_a=%d; the driver expected %d/%d" % (eid, seg["n_b"], seg["n_a"], nb, na))
    print()

    ask("Normal running: Pico drives A = B for %d minutes; no false alarm expected. Ready?" % a.normal_min)
    pi.mark("normal start")
    hz = speeds[len(speeds) // 2]
    pico("go(%d, hz=%d, both=True)" % (a.normal_min * 60 * hz, hz))
    pi.mark("normal end")

    trace = pi.trace_stop()
    data = pi.chain()
    rep.save("trace.txt", trace)
    rep.save("chain.bin", data)
    recs, warns, _ = cpchain.verify_export(data)
    samples, marks = parse_trace(trace.splitlines())

    rep("M9 scaled feed on the rig, %s; chain %d records, verifies; %d um/tick; ratio model: %s"
        % (time.strftime("%Y-%m-%d %H:%M:%S"), len(recs), upt, next((w for w in warns if "model" in w), "fixed tolerance")))
    rep("Detection = SCALED_FEED time - the trace sample where B passes the scaled segment's start (Pi clock).")
    rep("%-16s %-7s %-7s %-12s %-9s %-12s %-12s %s"
        % ("setting", "runs", "det 10/10", "latency s", "ratio", "not counted", "Pico mm", "result"))
    res = m9_episodes(recs, samples, marks, upt)
    by = {}
    for r in res:
        key = r["id"].rsplit("_", 1)[0]   # k<..>_hz<..>
        by.setdefault(key, []).append(r)
    all_ok = bool(res)
    for key, rs in by.items():
        detected = [r for r in rs if "latency_s" in r]
        passed = sum(r["ok"] for r in rs)
        lat = [r["latency_s"] for r in detected]
        errs = [r["err_mm"] for r in rs if "err_mm" in r]
        ok = passed == len(rs)
        all_ok &= ok
        rep("%-16s %-7d %-7s %-12s %-9s %-12s %-12s %s" % (
            key.replace("_", " "), len(rs), "%d/%d" % (len(detected), len(rs)),
            "%.3f-%.3f" % (min(lat), max(lat)) if lat else "-",
            "%.3f" % (sum(r["ratio"] for r in detected) / len(detected)) if detected else "-",
            "+-%.1f mm" % max(abs(e) for e in errs) if errs else "-",
            "<= 1 tick" if errs and max(abs(e) for e in errs) <= upt / 1000.0 + 1e-6 else ("off" if errs else "-"),
            "PASS" if ok else "FAIL (%s)" % "; ".join(sorted({r.get("why", "") for r in rs if not r["ok"]}))))

    nm = m5_normal(recs, samples, marks)
    if not nm:
        rep("Normal running: no start/end marks in the trace -> FAIL")
        all_ok = False
    else:
        rep("Normal running (A = B): %.0f s, A %d ticks, B %d ticks; alarms: %s -> %s" % (
            nm["secs"], nm["ticks_a"], nm["ticks_b"], nm["alarms"] or "none",
            "PASS" if nm["ok"] else "FAIL" + (" (wheel not turning)" if not nm["ticks_b"] else "")))
        all_ok &= nm["ok"]
    rep("M9: %d/%d episodes caught within %.1f s with the right distance; %s"
        % (sum(r["ok"] for r in res), len(res), SCALED_LIMIT_S, "PASSED" if all_ok else "FAILED"))
    for w in warns:
        rep("note: " + w)
    rep.close()
    return 0 if all_ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default=os.environ.get("CP_HOST", "qnxuser@qnxpi.local"))
    sub = ap.add_subparsers(dest="test", required=True)
    p1 = sub.add_parser("m1")
    p1.add_argument("part", choices=["magnet", "pico"])
    p5 = sub.add_parser("m5")
    p5.add_argument("--trials", type=int, default=10)
    p5.add_argument("--normal-min", type=int, default=10)
    p5.add_argument("--hold", type=int, default=5, help="seconds the switch stays open")
    p5.add_argument("--settle", type=int, default=5, help="seconds after closing before the next trial")
    p6 = sub.add_parser("m6")
    p6.add_argument("--trials", type=int, default=10, help="good {2} fires needed; coupling bumps are redone")
    p6.add_argument("--hold", type=int, default=8, help="seconds to hold both feeds off (>= the 5 s rule window)")
    p6.add_argument("--settle", type=int, default=3, help="seconds after re-closing before the next trial")
    p6.add_argument("--offmin", type=int, default=2, help="minutes of motor-off, no-false-alarm")
    p7 = sub.add_parser("m7")
    p7.add_argument("--trials", type=int, default=10)
    p7.add_argument("--registry", default="192.168.2.1")
    p7.add_argument("--vin", default="CLOCKPROOF-DEMO-0001",
                    help="must match the live chain's GENESIS; the auto-restart after each pull passes it")
    p7.add_argument("--device-id",
                    help="resume by 32-hex device-ID hash instead of VIN (sets DEVICE_ID on the restart); "
                         "use when the chain was device-ID resumed and no VIN is available")
    p7.add_argument("--poll", type=float, default=0.2)
    p9 = sub.add_parser("m9")
    p9.add_argument("--runs", type=int, default=10, help="runs per (k, speed) setting")
    p9.add_argument("--k", default="0.9,0.8,0.6", help="scale factors A/B to test")
    p9.add_argument("--speeds", default="1250,600,200", help="B pulse rates (Hz) to test")
    p9.add_argument("--before", type=float, default=2.0, help="seconds of healthy A=B before scaling")
    p9.add_argument("--during", type=float, default=6.0, help="seconds of scaled A=k*B")
    p9.add_argument("--after", type=float, default=3.0, help="seconds of healthy A=B after scaling")
    p9.add_argument("--normal-min", type=int, default=10, help="minutes of A=B with no false alarm")
    a = ap.parse_args(argv)
    pi = Pi(a.host)
    return {"m1": m1, "m5": m5, "m6": m6, "m7": m7, "m9": m9}[a.test](pi, a)


if __name__ == "__main__":
    sys.exit(main())
