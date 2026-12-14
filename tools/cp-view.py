#!/usr/bin/env python3
"""Live filming HUD for the clockproof rig (run on the Mac). Read-only; nothing is
replayed or invented — every figure is the Pi's own /dev/odo/status and every event
is a line the notary or uplink wrote to its log, read live over two ssh connections.

    tools/cp-view.py [--host qnxuser@qnxpi.local] [--device <32-hex>]
                     [--registry-pub examples/registry.pub]
                     [--db ~/Projects/clockproof-registry/registry.sqlite]
                     [--interval 0.5]

A pinned panel shows the chain head (seq, boot, odometer + witness km), the registry
anchor, and the alarm state (gap, blocker, scaled feed, tamper, IMU, motion). Below it
a timestamped log streams the notary's ANCHORED / POWERLOSS / GAP / CONFIG and the
registry's verdict per upload (OK / ROLLBACK / FORK), coloured; the panel turns red the
moment the registry reports ROLLBACK or FORK. On exit (Ctrl-C) the closing panel pulls
the chain, exports the registry bundle and runs cp-certificate.py with the pinned key:
the verdict, the registry key fingerprint, and the rollback/fork incident counts from
the signed statement. Like the fault-campaign filming view, it is live only — there is
no replay mode, and it writes nothing to the car.

Times in the event log are the Mac's clock (the Pi has no RTC).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

SSH = ["ssh", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR", "-o", "MACs=hmac-sha2-256",
       "-o", "ServerAliveInterval=5", "-o", "ConnectTimeout=5"]
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

C = {k: f"\x1b[{v}m" for k, v in dict(
    rst="0", b="1", dim="2", cyan="38;5;51", teal="38;5;37", green="38;5;46", red="38;5;196",
    mag="38;5;201", yel="38;5;226", grey="38;5;244", white="38;5;255", org="38;5;208").items()}

HUD_H = 10
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
lock = threading.Lock()
_closing = threading.Event()    # once set, the event stream goes silent so the closing panel is clean
_procs = []                     # live ssh Popen handles, terminated on exit
_procs_lock = threading.Lock()

tele = {}                       # latest /dev/odo/status
state = {"phase": "LINKING", "verdict": None, "link": False, "t_link": 0.0,
         "anchors": 0, "rollback": 0, "fork": 0, "powerloss": 0}


def w(s):
    sys.stdout.write(s.replace("\n", "\r\n"))


def vis(s):
    return len(ANSI.sub("", s))


def bar(frac, width):
    f = max(0, min(width, int(round(frac * width))))
    return C["cyan"] + "█" * f + C["grey"] + "░" * (width - f) + C["rst"]


def stamp():
    return C["grey"] + time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}" + C["rst"]


# ---- the pinned HUD panel ----------------------------------------------------

def hud():
    cols = shutil.get_terminal_size((100, 30)).columns
    inner = max(40, cols - 4)
    t = tele
    blink = int(time.time() * 2) % 2 == 0
    down = not state["link"] or t.get("down")
    verdict = state["verdict"]

    def row(text):
        return C["teal"] + " ║ " + C["rst"] + text + " " * max(0, inner - 1 - vis(text)) + C["teal"] + "║" + C["rst"]

    phase = state["phase"]
    pcol = C["red"] if phase in ("ROLLBACK", "FORK", "DOWN") else (
        C["green"] if phase in ("ANCHORING", "VERIFIED") else C["mag"])
    title = f" QNX 8.0 · RASPBERRY PI 5 · CLOCKPROOF · {phase} "
    top = "═" * max(0, inner - vis(title) - 1)
    lines = [C["teal"] + " ╔═" + C["b"] + pcol + title + C["rst"] + C["teal"] + top + "╗" + C["rst"]]

    # chain head
    if down:
        dot = C["red"] + ("●" if blink else " ") + C["rst"]
        s = C["red"] + C["b"] + "LINK DOWN" + C["rst"] + C["grey"] + "  (rig off or ssh unreachable)" + C["rst"]
        lines.append(row(f"{dot} " + s))
    else:
        dot = C["green"] + "●" + C["rst"]
        s = (C["white"] + "CHAIN HEAD   " + C["rst"] + C["b"] + f"seq {t.get('seq', 0):>6}" + C["rst"]
             + C["grey"] + f"   boot {t.get('boot', '-')}   last {t.get('last_event', '-')}" + C["rst"])
        lines.append(row(f"{dot} " + s))

    # odometer + witness
    km = t.get("km", 0.0)
    kmb = t.get("km_b", 0.0)
    bw = max(10, min(32, inner - 46))
    frac = (km / kmb) if kmb else 0.0
    s1 = C["white"] + "ODOMETER    " + C["rst"] + C["cyan"] + C["b"] + f"{km:9.3f} km" + C["rst"] + " "
    s2 = C["grey"] + f"  witness {kmb:9.3f} km" + C["rst"]
    lines.append(row(s1 + bar(frac, bw) + s2))

    # registry anchor + last verdict
    vtxt = {"OK": C["green"] + "OK", "ROLLBACK": C["red"] + C["b"] + "ROLLBACK",
            "FORK": C["red"] + C["b"] + "FORK"}.get(verdict, C["grey"] + (verdict or "—"))
    s = (C["white"] + "REGISTRY     " + C["rst"] + f"anchor {t.get('anchor', 0):>6}"
         + C["grey"] + f"   gap {'yes' if t.get('in_gap') else 'no'}   last verdict " + C["rst"]
         + vtxt + C["rst"])
    lines.append(row(s))

    # integrity
    tsig = t.get("tamper_signed", 0)
    tsup = t.get("tamper_suppressed", 0)
    integ_red = tsig or tsup or t.get("blocker")
    icol = C["red"] if integ_red else C["green"]
    s = (C["white"] + "INTEGRITY    " + C["rst"] + icol
         + f"tamper signed {tsig}  suppressed {tsup}" + C["rst"]
         + C["grey"] + f"   blocker {t.get('blocker', 0)}   scaled {t.get('scaled', 0)}"
         f"   ratio {t.get('ratio_ppm', 0)} ppm" + C["rst"])
    lines.append(row(s))

    # sensors / sampler
    imu = t.get("imu", "-")
    s = (C["white"] + "SENSORS      " + C["rst"]
         + C["grey"] + f"IMU {imu}  errs {t.get('imu_errors', 0)}  motion q15 {t.get('motion_q15', 0)}"
         f"   sampler missed {t.get('sampler_missed', 0)}  gap_max {t.get('sampler_gap_max_ns', 0)} ns" + C["rst"])
    lines.append(row(s))

    # tally + phase marker
    tally = (C["white"] + "THIS SESSION " + C["rst"]
             + C["green"] + f"anchors {state['anchors']}" + C["rst"] + "   "
             + (C["red"] if state["rollback"] else C["grey"]) + f"ROLLBACK {state['rollback']}" + C["rst"] + "   "
             + (C["red"] if state["fork"] else C["grey"]) + f"FORK {state['fork']}" + C["rst"] + "   "
             + (C["org"] if state["powerloss"] else C["grey"]) + f"POWERLOSS {state['powerloss']}" + C["rst"])
    ph = f"[ {phase} ]"
    pad = " " * max(2, inner - 1 - vis(tally) - len(ph))
    lines.append(row(tally + pad + pcol + C["b"] + ph + C["rst"]))

    lines.append(C["teal"] + " ╚" + "═" * inner + "╝" + C["rst"])
    lines.append("")

    with lock:
        w("\x1b7")
        for i, l in enumerate(lines[:HUD_H]):
            w(f"\x1b[{i + 1};1H\x1b[2K" + l)
        w("\x1b8")
        sys.stdout.flush()


def _track(p):
    with _procs_lock:
        _procs.append(p)


def _kill_all():
    with _procs_lock:
        for p in _procs:
            try:
                p.terminate()
            except Exception:
                pass


def log(text):          # event-stream line; silenced once the closing panel takes over
    if _closing.is_set():
        return
    with lock:
        w(stamp() + "  " + text + "\n")
        sys.stdout.flush()


def say(text):          # unconditional line, for the closing panel
    with lock:
        w(stamp() + "  " + text + "\n")
        sys.stdout.flush()


# ---- live sources ------------------------------------------------------------

def status_source(host, interval, stop):
    cmd = f"while :; do cat /dev/odo/status 2>/dev/null || echo '{{\"down\":1}}'; sleep {interval}; done"
    while not stop.is_set():
        try:
            p = subprocess.Popen(SSH + [host, cmd], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            _track(p)
            for line in p.stdout:
                if stop.is_set():
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("down"):
                    state["link"] = False
                else:
                    tele.clear(); tele.update(d)
                    state["link"] = True
                    if state["phase"] in ("LINKING", "DOWN"):
                        state["phase"] = "ANCHORING"
        except Exception:
            state["link"] = False
        finally:
            try:
                p.terminate()
            except Exception:
                pass
        if not stop.is_set():
            state["link"] = False
            time.sleep(1.0)


UP_RE = re.compile(r"sent seq (\d+)\.\.(\d+): ([A-Z_]+), anchored seq (\d+)(?:: (.*))?")
NT_RE = re.compile(r"odo-notary: seq (\d+) ([A-Z_]+)")


def log_source(host, stop, start_seq, start_t):
    # one connection, both logs; route by the "odo-uplink:" / "odo-notary:" marker in each line.
    # QNX tail -f is not implemented (notify_add: Function not implemented), so poll line counts
    # and emit only newly-appended lines. Re-seeds to the current end on (re)connect, so a reboot
    # that recreates a log never replays its backlog.
    cmd = (
        "sh -c '"
        "A=/data/var/log/cp-uplink.log; B=/data/var/log/cp-notary.log; "
        "l1=$(wc -l < \"$A\" 2>/dev/null || echo 0); l2=$(wc -l < \"$B\" 2>/dev/null || echo 0); "
        "while :; do "
        "c1=$(wc -l < \"$A\" 2>/dev/null || echo \"$l1\"); "
        "if [ \"$c1\" -gt \"$l1\" ]; then tail -n +$((l1+1)) \"$A\"; l1=$c1; fi; "
        "c2=$(wc -l < \"$B\" 2>/dev/null || echo \"$l2\"); "
        "if [ \"$c2\" -gt \"$l2\" ]; then tail -n +$((l2+1)) \"$B\"; l2=$c2; fi; "
        "sleep 1; "
        "done'"
    )
    seen = set()
    while not stop.is_set():
        try:
            p = subprocess.Popen(SSH + [host, cmd], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            _track(p)
            for line in p.stdout:
                if stop.is_set():
                    break
                line = line.rstrip("\n")
                if line in seen:
                    continue
                m = UP_RE.search(line)
                if m and "odo-uplink:" in line:
                    seen.add(line)
                    lo, hi, status, acked, detail = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
                    ts = line.split()[0]
                    if ts < start_t:               # backlog on (re)connect
                        continue
                    state["verdict"] = status
                    if status == "OK":
                        continue                   # OK uploads are the quiet norm; don't flood the log
                    if status == "ROLLBACK":
                        state["rollback"] += 1; state["phase"] = "ROLLBACK"
                        log(C["red"] + C["b"] + f"▲ REGISTRY: ROLLBACK" + C["rst"]
                            + C["grey"] + f"  head behind the anchor (seq {lo}..{hi}; detail: {detail or '-'})" + C["rst"])
                    elif status == "FORK":
                        state["fork"] += 1; state["phase"] = "FORK"
                        log(C["red"] + C["b"] + f"✖ REGISTRY: FORK" + C["rst"]
                            + C["grey"] + f"  divergent history past the anchor (seq {lo}..{hi}; detail: {detail or '-'})" + C["rst"])
                    else:
                        log(C["org"] + f"⚠ REGISTRY: {status}" + C["rst"] + C["grey"] + f"  seq {lo}..{hi} {detail or ''}" + C["rst"])
                    continue
                if "notary signed ANCHORED for seq" in line and "odo-uplink:" in line:
                    seen.add(line)
                    n = re.search(r"seq (\d+)", line)
                    if n and int(n.group(1)) > start_seq:
                        log(C["teal"] + f"✎ notary signed ANCHORED" + C["rst"] + C["grey"] + f"  seq {n.group(1)} (registry-acked)" + C["rst"])
                    continue
                m = NT_RE.search(line)
                if m:
                    seq, name = int(m.group(1)), m.group(2)
                    if seq <= start_seq:
                        continue
                    key = f"nt{seq}{name}"
                    if key in seen:
                        continue
                    seen.add(key)
                    if name == "ANCHORED":
                        state["anchors"] += 1
                        km = tele.get("km", 0.0)
                        log(C["green"] + "● ANCHORED" + C["rst"] + C["grey"] + f"   seq {seq}   {km:.3f} km" + C["rst"])
                    elif name == "POWERLOSS":
                        state["powerloss"] += 1
                        log(C["org"] + C["b"] + "⚡ POWERLOSS" + C["rst"] + C["grey"] + f"  seq {seq}  (unclean shutdown recorded honestly)" + C["rst"])
                    elif name in ("GAP", "RESUME", "CONFIG", "BOOT", "SHUTDOWN"):
                        log(C["grey"] + f"· {name}" + C["rst"] + C["grey"] + f"   seq {seq}" + C["rst"])
                    elif name in ("BLOCKER_SUSPECT", "SENSOR_MISMATCH", "RECEIPT_REJECTED", "TAMPER_SUMMARY", "COUNTER_RESET"):
                        log(C["red"] + f"! {name}" + C["rst"] + C["grey"] + f"   seq {seq}" + C["rst"])
            if len(seen) > 4000:
                seen = set(list(seen)[-2000:])
        except Exception:
            pass
        if not stop.is_set():
            time.sleep(1.0)


# ---- closing certificate panel ----------------------------------------------

def closing_panel(host, device, pub, db):
    say(C["mag"] + "building the point-in-time certificate (export bundle + pinned key)…" + C["rst"])
    tmp = subprocess.run(["mktemp", "-d"], capture_output=True, text=True).stdout.strip()
    # cp-certificate / cp-registry need pynacl from the repo venv; the live HUD itself is stdlib-only
    # and may run under any python, so pick the venv interpreter explicitly when it exists.
    venv_py = os.path.join(REPO, ".venv", "bin", "python")
    py = venv_py if os.path.exists(venv_py) else sys.executable
    chain = os.path.join(tmp, "chain.bin")
    try:
        with open(chain, "wb") as f:
            subprocess.run(SSH + [host, "cat /dev/odo/chain"], stdin=subprocess.DEVNULL, stdout=f,
                           stderr=subprocess.DEVNULL, check=True)
        pre = os.path.join(tmp, "bundle")
        subprocess.run([py, os.path.join(REPO, "tools", "cp-registry.py"), "--db", db,
                        "export-bundle", device, pre], cwd=REPO, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cj = subprocess.run([py, os.path.join(REPO, "tools", "cp-certificate.py"), chain,
                             "--registry-pub", pub, "--receipts", pre + ".receipts",
                             "--statement", pre + ".statement", "--json"],
                            cwd=REPO, capture_output=True, text=True)
        f = json.loads(cj.stdout)
    except Exception as e:
        say(C["red"] + f"certificate step failed: {e}" + C["rst"])
        return
    verdict = f.get("verdict", "?")
    rc = f.get("receipts") or {}
    anchors = rc.get("anchors", [])
    ok = sum(a.get("verdict") == "VERIFIED" for a in anchors)
    orph = sum(a.get("verdict") == "orphan receipt (harmless)" for a in anchors)
    fp = rc.get("pinned_fingerprint") or f.get("key_fingerprint") or "—"
    inc = rc.get("incidents") or {}
    rb = inc.get("rollback_count", state["rollback"])
    fk = inc.get("fork_count", state["fork"])
    state["verdict"] = verdict
    state["phase"] = verdict if verdict in ("VERIFIED", "ROLLBACK", "FORK") else "DONE"
    vcol = C["green"] if verdict == "VERIFIED" else C["red"]
    hud()
    say("")
    say(C["b"] + "══ CERTIFICATE ══" + C["rst"])
    say("  verdict:            " + vcol + C["b"] + verdict + C["rst"])
    say("  registry key:       " + C["cyan"] + str(fp) + C["rst"])
    say(f"  anchors:            {C['green']}{ok} VERIFIED{C['rst']}  +  {C['grey']}{orph} orphan (harmless){C['rst']}")
    say(f"  refused uploads:    {C['red'] if rb else C['grey']}ROLLBACK {rb}{C['rst']}   "
        f"{C['red'] if fk else C['grey']}FORK {fk}{C['rst']}")
    say(C["grey"] + f"  (device {device}, bundle {len(anchors)} anchors)" + C["rst"])


def main(argv=None):
    ap = argparse.ArgumentParser(description="Live filming HUD for the clockproof rig (read-only, live).")
    ap.add_argument("--host", default="qnxuser@qnxpi.local")
    ap.add_argument("--device", default="4f3a514f0cd16d1997fefb5d037f471a")
    ap.add_argument("--registry-pub", default=os.path.join(REPO, "examples", "registry.pub"))
    ap.add_argument("--db", default=os.path.expanduser("~/Projects/clockproof-registry/registry.sqlite"))
    ap.add_argument("--interval", type=float, default=0.5, help="seconds between status reads")
    a = ap.parse_args(argv)
    if not sys.stdout.isatty():
        print("cp-view.py is a live terminal HUD; run it in a terminal.", file=sys.stderr)
        return 2

    # seed the start markers so the event log shows only NEW events, not the log backlog
    start_t = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        raw = subprocess.run(SSH + [a.host, "cat /dev/odo/status"], stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=8).stdout
        start_seq = json.loads(raw).get("seq", 0)
    except Exception:
        start_seq = 0

    stop = threading.Event()
    rows = shutil.get_terminal_size((100, 30)).lines
    w("\x1b[2J\x1b[H\x1b[?25l")
    w("\n" * HUD_H)
    w(f"\x1b[{HUD_H + 1};{rows}r\x1b[{HUD_H + 1};1H")
    log(C["grey"] + f"linking to {a.host} … (device {a.device[:8]}…, head seq {start_seq})" + C["rst"])

    th = [threading.Thread(target=status_source, args=(a.host, max(1, int(a.interval)) if a.interval >= 1 else a.interval, stop), daemon=True),
          threading.Thread(target=log_source, args=(a.host, stop, start_seq, start_t), daemon=True)]
    for x in th:
        x.start()
    try:
        while True:
            hud()
            time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    finally:
        # Silence the event stream and actually stop the ssh readers BEFORE the closing panel,
        # so no late ANCHORED line interleaves with the certificate on screen/tape.
        _closing.set()
        stop.set()
        _kill_all()
        for x in th:
            x.join(timeout=2)
        state["phase"] = "VERIFYING"
        hud()
        with lock:
            w(f"\x1b[r\x1b[{HUD_H + 1};1H")   # release scroll region, cursor below the panel
            sys.stdout.flush()
        try:
            closing_panel(a.host, a.device, a.registry_pub, a.db)
        except Exception as e:
            say(C["red"] + f"closing panel error: {e}" + C["rst"])
        with lock:
            w("\x1b[?25h\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
