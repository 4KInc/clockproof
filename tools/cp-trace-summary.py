#!/usr/bin/env python3
"""Summarise a QNX kernel trace (traceprinter text) for the sampler's core.

    cp-trace-summary.py trace.txt [--cpu 3] [--name odo-sampler] [--top 10]

traceprinter (from the SDP, on the Mac) turns the tracelogger .kev file into text;
this reads that text and reports, from the trace alone:
  - events per CPU and the time covered;
  - per CPU, which threads held the CPU and for how long (THRUNNING to the next
    THRUNNING on the same CPU);
  - on the sampler's CPU, every interval in which another thread held it: count,
    total, longest, by thread, and the longest intervals with their start times.
Interrupts handled without a thread switch do not appear as a THRUNNING, so they
are counted (INT_DELIVER) but not timed. Times come from the trace's own clock
(TRACE_CYCLES_PER_SEC).
"""
import argparse
import re
import sys
from collections import defaultdict

EV = re.compile(r"^t:0x([0-9a-f]+) CPU:(\d+) (\S+)\s*:(\S+)\s*(.*)$")
RUN = re.compile(r"pid:(\d+) tid:(\d+)")
FIELD = re.compile(r"^\s+(pid|tid|name):(.*)$")


def parse(lines):
    """-> dict(hz, header, events=[(t, cpu, cls, ev, rest)], names={(pid, tid|None): name})"""
    hdr, events, names = {}, [], {}
    block, cur = None, {}

    def close():
        if block and "pid" in cur and "name" in cur:
            pid = int(cur["pid"])
            tid = int(cur["tid"]) if block == "PROCTHREAD_NAME" and "tid" in cur else None
            names[(pid, tid)] = cur["name"].strip()

    for line in lines:
        line = line.rstrip("\n")
        m = EV.match(line)
        if m:
            close()
            t, cpu, cls, ev, rest = int(m.group(1), 16), int(m.group(2)), m.group(3), m.group(4), m.group(5)
            events.append((t, cpu, cls, ev, rest))
            block, cur = (ev if ev in ("PROCCREATE_NAME", "PROCTHREAD_NAME") else None), {}
            continue
        f = FIELD.match(line)
        if f and block:
            cur[f.group(1)] = f.group(2)
            continue
        if "::" in line:
            k, _, v = line.partition("::")
            hdr[k.strip()] = v.strip()
    close()
    hz = int(hdr.get("TRACE_CYCLES_PER_SEC", "0") or 0)
    if not hz:
        raise ValueError("no TRACE_CYCLES_PER_SEC in the header: not traceprinter output?")
    return {"hz": hz, "header": hdr, "events": events, "names": names}


def name_of(tr, pid, tid):
    n = tr["names"]
    proc = n.get((pid, None), "pid %d" % pid).split("/")[-1]
    th = n.get((pid, tid))
    return "%s %d/%d%s" % (proc, pid, tid, " (%s)" % th if th and th != proc else "")


def runs(tr):
    """-> {cpu: [(start, end, pid, tid)]} from consecutive THRUNNING events per CPU."""
    last, out = {}, defaultdict(list)
    end = max(e[0] for e in tr["events"])
    for t, cpu, cls, ev, rest in tr["events"]:
        if cls == "THREAD" and ev == "THRUNNING":
            m = RUN.search(rest)
            if not m:
                continue
            if cpu in last:
                s, pid, tid = last[cpu]
                out[cpu].append((s, t, pid, tid))
            last[cpu] = (t, int(m.group(1)), int(m.group(2)))
    for cpu, (s, pid, tid) in last.items():
        out[cpu].append((s, end, pid, tid))
    return out


def find_pid(tr, name):
    for (pid, tid), n in tr["names"].items():
        if tid is None and n.split("/")[-1] == name:
            return pid
    return None


def us(cycles, hz):
    return cycles * 1e6 / hz


def summary(tr, cpu=3, name="odo-sampler", top=10):
    hz, ev = tr["hz"], tr["events"]
    out = []
    t0, t1 = min(e[0] for e in ev), max(e[0] for e in ev)
    span = t1 - t0
    h = tr["header"]
    out.append("Trace: %s, %s, %s CPUs, %d cycles/s" % (h.get("TRACE_DATE", "?"), h.get("TRACE_MACHINE", "?"),
                                                       h.get("TRACE_CPU_NUM", "?"), hz))
    out.append("tracelogger: %s" % h.get("TRACE_TRACELOGGER_ARGS", "?"))
    out.append("Covered: %.3f s, %d events" % (span / hz, len(ev)))
    per = defaultdict(int)
    ints = defaultdict(int)
    for t, c, cls, e, rest in ev:
        per[c] += 1
        if e == "INT_DELIVER":
            ints[c] += 1
    out.append("Events per CPU: " + ", ".join("CPU %d: %d" % (c, per[c]) for c in sorted(per)))
    out.append("INT_DELIVER per CPU: " + ", ".join("CPU %d: %d" % (c, ints[c]) for c in sorted(per)))

    sp = find_pid(tr, name)
    R = runs(tr)
    for c in sorted(R):
        share = defaultdict(int)
        for s, e, pid, tid in R[c]:
            share[(pid, tid)] += e - s
        total = sum(share.values()) or 1
        out.append("")
        out.append("CPU %d: who held it (%d switches)" % (c, len(R[c])))
        for (pid, tid), d in sorted(share.items(), key=lambda x: -x[1])[:top]:
            out.append("  %6.2f %%  %10.1f us  %s" % (100.0 * d / total, us(d, hz), name_of(tr, pid, tid)))

    out.append("")
    if sp is None:
        out.append("%s not found in the trace's process names" % name)
        return "\n".join(out), None
    if cpu not in R:
        out.append("No thread switches recorded on CPU %d: the trace has no data for it" % cpu)
        return "\n".join(out), None
    away = [(s, e, pid, tid) for s, e, pid, tid in R[cpu] if pid != sp]
    # merge back-to-back intervals: the sampler is displaced from the first until it runs again
    merged = []
    for s, e, pid, tid in away:
        if merged and merged[-1][1] == s:
            merged[-1][1] = e
            merged[-1][2].append((pid, tid, e - s))
        else:
            merged.append([s, e, [(pid, tid, e - s)]])
    by = defaultdict(lambda: [0, 0, 0])
    for s, e, pid, tid in away:
        b = by[(pid, tid)]
        b[0] += 1
        b[1] += e - s
        b[2] = max(b[2], e - s)
    held = sum(e - s for s, e, pid, tid in R[cpu] if pid == sp)
    lens = sorted(m[1] - m[0] for m in merged)
    res = {"pid": sp, "displacements": len(merged), "total_us": us(sum(lens), hz),
           "max_us": us(lens[-1], hz) if lens else 0.0, "held_pct": 100.0 * held / max(1, span)}
    out.append("CPU %d and %s (pid %d): the sampler held CPU %d for %.3f %% of the trace" %
               (cpu, name, sp, cpu, res["held_pct"]))
    out.append("Displaced %d times, %.1f us in total, longest %.1f us" %
               (res["displacements"], res["total_us"], res["max_us"]))
    if lens:
        out.append("Displacement lengths: median %.1f us, longest %.1f us; over 100 us: %d" %
                   (us(lens[len(lens) // 2], hz), us(lens[-1], hz), sum(1 for x in lens if us(x, hz) > 100)))
    out.append("By thread (count, total, longest single run):")
    for (pid, tid), (n, tot, mx) in sorted(by.items(), key=lambda x: -x[1][1]):
        out.append("  %4d  %10.1f us  %8.1f us  %s" % (n, us(tot, hz), us(mx, hz), name_of(tr, pid, tid)))
    out.append("Longest displacements (start from the first event, length, threads):")
    for s, e, parts in sorted(merged, key=lambda m: m[0] - m[1])[:top]:
        out.append("  +%9.6f s  %8.1f us  %s" % ((s - t0) / hz, us(e - s, hz), ", ".join(
            "%s %.1f us" % (name_of(tr, pid, tid), us(d, hz)) for pid, tid, d in parts)))
    return "\n".join(out), res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("trace", help="traceprinter output (text)")
    ap.add_argument("--cpu", type=int, default=3)
    ap.add_argument("--name", default="odo-sampler")
    ap.add_argument("--top", type=int, default=10)
    a = ap.parse_args(argv)
    with open(a.trace, errors="replace") as f:
        tr = parse(f)
    text, _ = summary(tr, a.cpu, a.name, a.top)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
