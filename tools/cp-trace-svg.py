#!/usr/bin/env python3
"""The Step 5 attack-and-recover timeline, as a dark SVG for the README/slides.

    .venv/bin/python tools/cp-trace-svg.py [results-dir] [out.svg]

Every label is read or recomputed from the Step 5 results directory
(default results/rig/step5-rollback-fork-20261213-115918), so the figure cannot
drift from the run: registry anchor, rolled-back and forked seqs, the odometer,
the certificate verdicts, the refused-upload counts and the pinned fingerprint
all come from the files there.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import cpchain as cc  # noqa: E402

DEFAULT_DIR = "results/rig/step5-rollback-fork-20261213-115918"

# Dark, accessible palette (sufficient contrast on the surface; semantics by hue + label).
SURFACE, PANEL, TEXT, MUTED, LINE = "#16181d", "#1e2128", "#ececec", "#9ba1ac", "#3a3f4a"
BLUE, AMBER, RED, GREEN = "#4f9bf0", "#d28e05", "#e5484d", "#30a46c"
W, H = 1120, 420


def read(d, name):
    with open(os.path.join(ROOT, d, name)) as h:
        return h.read()


def grp(pattern, text, *, n=1):
    m = re.search(pattern, text)
    if not m:
        raise SystemExit(f"cp-trace-svg: pattern {pattern!r} not found (results drifted?)")
    return m.group(n)


def gather(d):
    rb_log = read(d, "5.3-registry-log.txt")
    fk_log = read(d, "5.4-registry-log.txt")
    imgB = read(d, "cardB-image-verify.txt")
    resume = read(d, "5.5-RESUME-PASS.md")
    rb_v = json.loads(read(d, "rollback-verdict.json"))
    fk_v = json.loads(read(d, "fork-verdict.json"))
    rs_v = json.loads(read(d, "5.5-resumed-verdict.json"))
    inc = (rs_v.get("receipts") or {}).get("incidents") or {}
    _, recs = cc.split_export(open(os.path.join(ROOT, d, "A-forked-export.bin"), "rb").read())
    fp = cc.fingerprint(open(os.path.join(ROOT, "examples", "registry.pub"), "rb").read())
    return {
        "anchor": grp(r"anchor seq (\d+)", rb_log),
        "rb_head": grp(r"head seq (\d+)", rb_log),
        "fk_seq": grp(r"seq (\d+) does not chain", fk_log),
        "fk_anchor": grp(r"does not chain from the anchored seq (\d+)", fk_log),
        "b_img": grp(r"head seq (\d+)", imgB),
        "a_img": grp(r"A was (\d+)", imgB),
        "resume_anchor": grp(r"anchored seq (\d+)", resume),
        "km": f"{rb_v['km']:.3f}",
        "rb_verdict": rb_v["verdict"], "fk_verdict": fk_v["verdict"], "rs_verdict": rs_v["verdict"],
        "rollback_count": inc["rollback_count"], "fork_count": inc["fork_count"],
        "fork_records": len(recs), "fp": fp, "device": rs_v["device_id"][:8],
    }


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def svg(g):
    # Six stations across the timeline; colour carries the phase, the label names it.
    stations = [
        (BLUE,  "Anchored",      f"card B · head {g['b_img']}",      f"registry anchor {g['anchor']}"),
        (AMBER, "Restore card A", f"older image · head {g['a_img']}", "card swapped in"),
        (RED,   g["rb_verdict"],  f"head {g['rb_head']} behind",       f"anchor {g['anchor']}"),
        (AMBER, "Drive past",     "wheel turn · 2nd witness",         f"head → {g['fk_seq']}"),
        (RED,   g["fk_verdict"],  f"seq {g['fk_seq']} ≠ anchor {g['fk_anchor']}", f"CHAIN OK {g['fork_records']:,}, still rejected"),
        (GREEN, g["rs_verdict"],  "restore card B",                   f"anchor → {g['resume_anchor']}"),
    ]
    n = len(stations)
    x0, x1, cy = 90, W - 90, 150
    step = (x1 - x0) / (n - 1)
    xs = [x0 + i * step for i in range(n)]
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
         f'font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif">',
         f'<rect width="{W}" height="{H}" rx="14" fill="{SURFACE}"/>',
         f'<text x="40" y="52" fill="{TEXT}" font-size="23" font-weight="650">Clockproof — tamper, caught and recovered</text>',
         f'<text x="40" y="80" fill="{MUTED}" font-size="14">Full card-image restore on the Pi 5 at {g["km"]} km. '
         f'Every label from results/{DEFAULT_DIR.split("/")[-1]}/.</text>']
    # baseline
    s.append(f'<line x1="{xs[0]:.0f}" y1="{cy}" x2="{xs[-1]:.0f}" y2="{cy}" stroke="{LINE}" stroke-width="3"/>')
    for i, (col, title, l1, l2) in enumerate(stations):
        x = xs[i]
        if i:  # coloured segment leading into this station
            s.append(f'<line x1="{xs[i-1]:.0f}" y1="{cy}" x2="{x:.0f}" y2="{cy}" stroke="{col}" stroke-width="3"/>')
        s.append(f'<circle cx="{x:.0f}" cy="{cy}" r="9" fill="{col}" stroke="{SURFACE}" stroke-width="3"/>')
        # title above, two sublabels below, alternating height to avoid collisions
        ty = cy - 26 if i % 2 == 0 else cy - 26
        s.append(f'<text x="{x:.0f}" y="{ty:.0f}" fill="{col}" font-size="15" font-weight="650" text-anchor="middle">{esc(title)}</text>')
        s.append(f'<text x="{x:.0f}" y="{cy + 34}" fill="{TEXT}" font-size="12.5" text-anchor="middle">{esc(l1)}</text>')
        s.append(f'<text x="{x:.0f}" y="{cy + 52}" fill="{MUTED}" font-size="12" text-anchor="middle">{esc(l2)}</text>')
    # footer facts panel
    fy = H - 92
    s.append(f'<rect x="40" y="{fy}" width="{W-80}" height="64" rx="10" fill="{PANEL}"/>')
    facts = [("refused uploads", f'{g["rollback_count"]} ROLLBACK · {g["fork_count"]} FORK', RED),
             ("the registry remembers", "after recovery, incident counts persist", MUTED),
             ("pinned registry key", g["fp"], GREEN)]
    fx = 64
    colw = (W - 80 - 48) / len(facts)
    for i, (k, v, col) in enumerate(facts):
        x = fx + i * colw
        s.append(f'<text x="{x:.0f}" y="{fy+26}" fill="{MUTED}" font-size="11" text-transform="uppercase">{esc(k)}</text>')
        s.append(f'<text x="{x:.0f}" y="{fy+48}" fill="{col}" font-size="13.5" font-weight="600">{esc(v)}</text>')
    s.append(f'<text x="{W-40}" y="{H-14}" fill="{MUTED}" font-size="10.5" text-anchor="end">device {esc(g["device"])}… · Pi 5 · QNX 8.0</text>')
    s.append("</svg>")
    return "\n".join(s) + "\n"


def main(argv):
    d = argv[0] if len(argv) > 0 else DEFAULT_DIR
    out = argv[1] if len(argv) > 1 else os.path.join(ROOT, d, "step5-timeline.svg")
    g = gather(d)
    open(out, "w").write(svg(g))
    print(f"wrote {out}")
    print(f"  anchor {g['anchor']} · ROLLBACK head {g['rb_head']} · FORK seq {g['fk_seq']} · resume anchor {g['resume_anchor']}")
    print(f"  refused uploads {g['rollback_count']} ROLLBACK / {g['fork_count']} FORK · {g['km']} km · key {g['fp']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
