#!/usr/bin/env python3
"""Buyer-facing mileage certificate: one static HTML page from a chain export
and (optionally) the registry's state.

    cp-certificate.py chain.bin [--db registry.sqlite] [--pubkey key.pub] [-o cert.html] [--json]

The verdict comes only from the chain checks (signatures, links, rules) and the
registry's anchors; never from the ANCHORED records the car wrote about itself.
The page states what was checked and what was not. No external resources.

Verdicts, most serious first:
  TAMPERED     a record fails its signature or a chain rule
  UNKNOWN KEY  validly signed, but not by the key enrolled for this device
  FORK         differs from a record the registry already anchored
  ROLLBACK     behind (in records or km) what the registry already anchored
  VERIFIED     everything checked passes (the page says how far the registry vouches)
"""
import argparse
import datetime as dt
import html
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cpchain as cc  # noqa: E402

_spec = importlib.util.spec_from_file_location("cpreg", os.path.join(HERE, "cp-registry.py"))
reg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reg)

SERIOUS = {"TAMPER_ATTEMPT", "BLOCKER_SUSPECT", "SCALED_FEED", "SENSOR_MISMATCH", "COUNTER_RESET"}
NOTICE = {"POWERLOSS", "GAP"}


def km(mm):
    return round(mm / 1e6, 3)


# ---------------------------------------------------------------- facts

def facts(data, db=None, pubkey=None, stale_s=120, now=None):
    """Everything the certificate (and the Part F explainer) may say, as plain data."""
    f = {"verdict": None, "reason": None, "checks": [], "not_checked": [], "events": [],
         "device_id": None, "vin": None, "key_fingerprint": None, "key": None,
         "enrolled_fingerprint": None, "key_matches_enrolled": None, "registry": None}
    check = lambda ok, text: f["checks"].append({"ok": ok, "text": text})  # noqa: E731

    try:
        embedded, raws = cc.split_export(data)
    except cc.ChainError as e:
        f.update(verdict="TAMPERED", reason=f"The file is not a complete Clockproof export ({e.msg}).")
        return f
    if not raws:
        f.update(verdict="TAMPERED", reason="The export contains no records.")
        return f
    first = cc.parse(raws[0])
    f["device_id"] = first["device_id"].hex() if first["device_id"] else None

    dev_row = None
    if db is not None and f["device_id"]:
        dev_row = db.execute("SELECT * FROM devices WHERE device_id=?", (f["device_id"],)).fetchone()
    enrolled = bytes.fromhex(dev_row["pubkey"]) if dev_row else None
    if dev_row:
        f["vin"] = dev_row["vin"]
        f["enrolled_fingerprint"] = cc.fingerprint(enrolled)
    key = pubkey or enrolled or cc.genesis_key(raws[0]) or embedded
    key_source = ("the key given on the command line" if pubkey else
                  "the key enrolled with the registry" if enrolled else
                  "the key the chain names for itself (not independently trusted)")
    f["key"] = key.hex()
    f["key_fingerprint"] = cc.fingerprint(key)

    # 1. Chain on its own: every signature, link and rule.
    ck = cc.Checker(key)
    recs = []
    try:
        for i, raw in enumerate(raws):
            recs.append(ck.feed(raw, i))
    except cc.ChainError as e:
        other = cc.genesis_key(raws[0])
        if e.kind in ("SIGNATURE", "KEY") and enrolled and other and other != enrolled:
            try:
                cc.verify_export(data, other)
                f.update(verdict="UNKNOWN KEY", key_fingerprint=cc.fingerprint(other), key=other.hex(),
                         key_matches_enrolled=False,
                         reason=f"Every record is validly signed, but by key {cc.fingerprint(other)}, "
                                f"not the key enrolled for this car ({f['enrolled_fingerprint']}). "
                                "This is not the history of the enrolled device.")
                check(False, "Signed by the enrolled key")
                return _summary(f, [cc.parse(r) for r in raws], stale_s, now, db)
            except cc.ChainError:
                pass
        f.update(verdict="TAMPERED", bad_seq=e.index,
                 reason=f"Record {e.index} fails verification: {e.msg}. Records 0 to {e.index - 1} verify; "
                        f"nothing from record {e.index} on can be trusted.")
        check(True, f"Records 0 to {e.index - 1}: signatures, links and rules") if e.index > 0 else None
        check(False, f"Record {e.index}: {e.msg}")
        return _summary(f, recs, stale_s, now, db)

    if enrolled:
        f["key_matches_enrolled"] = key == enrolled
    check(True, f"All {len(recs)} signatures, checked with {key_source} ({f['key_fingerprint']})")
    check(True, "Every record links to the one before it (no record removed, inserted or reordered)")
    check(True, "Odometer and witness distance never decrease; boot, power-loss and counter rules hold")
    if recs[0]["version"] < 2:
        f["not_checked"].append("Device identity: this is a format v1 chain, which has none.")

    # 2. The registry: is this the latest history it has seen?
    if db is None:
        f["verdict"] = "VERIFIED"
        f["not_checked"].append("No registry was consulted, so this could be an older copy of the history "
                                "(for example a restored memory card). Only the registry can rule that out.")
        return _summary(f, recs, stale_s, now, db)
    if not dev_row:
        f["verdict"] = "VERIFIED"
        check(False, "Device enrolled with the registry")
        f["not_checked"].append("This device is not enrolled with the registry, so nothing shows this is "
                                "its latest history.")
        return _summary(f, recs, stale_s, now, db)

    res = reg.classify(db, f["device_id"], key, raws, now=now, commit=False)
    st = reg.status(db, stale_s, now=now)
    me = next(d for d in st if d["device_id"] == f["device_id"])
    a = db.execute("SELECT * FROM anchor WHERE device_id=?", (f["device_id"],)).fetchone()
    f["registry"] = {"anchored_seq": a["seq"], "anchored_km": km(a["dist_mm"]), "anchored_km_b": km(a["dist_b_mm"]),
                     "anchored_boot": a["boot_id"], "anchored_time": int(a["time"]),
                     "last_upload_age_s": me["last_upload_age_s"], "stale": me["stale"], "flag": me["flag"],
                     "classification": res["status"], "detail": res.get("detail")}
    head = recs[-1]
    if res["status"] == "ROLLBACK":
        f.update(verdict="ROLLBACK",
                 reason=f"This history is valid on its own, but the registry has already seen this car at "
                        f"{km(a['dist_mm']):.3f} km (record {a['seq']}). This copy ends at "
                        f"{km(head['dist_mm']):.3f} km (record {head['seq']}): it is an older copy.")
        check(False, f"At or beyond the registry's anchor (record {a['seq']}, {km(a['dist_mm']):.3f} km)")
    elif res["status"] == "FORK":
        f.update(verdict="FORK",
                 reason=f"This history differs from one the registry already anchored: {res.get('detail')}. "
                        "Two different histories exist for the same car.")
        check(False, "Matches every record the registry has anchored")
    elif res["status"] == "UNKNOWN_KEY":
        f.update(verdict="UNKNOWN KEY", reason=res.get("detail"))
        check(False, "Signed by the enrolled key")
    elif res["status"] == "OK":
        f["verdict"] = "VERIFIED"
        check(True, f"Matches the registry's anchored history up to record {a['seq']} "
                    f"({km(a['dist_mm']):.3f} km)")
        if head["seq"] > a["seq"]:
            f["not_checked"].append(
                f"Records {a['seq'] + 1} to {head['seq']} ({km(a['dist_mm']):.3f} to {km(head['dist_mm']):.3f} km) "
                "are verified by signature only: the registry has not seen them yet.")
    else:
        f.update(verdict="TAMPERED", reason=f"The registry rejects this history: {res.get('detail')}")
        check(False, f"Registry check: {res['status']}")
    if me["stale"]:
        f["not_checked"].append(f"The car has not reported to the registry for {me['last_upload_age_s']:.0f} s "
                                f"(longer than the {stale_s} s window). A rollback after its last report "
                                "would only show at its next report.")
    return _summary(f, recs, stale_s, now, db)


def _summary(f, recs, stale_s, now, db):
    f["not_checked"] += [
        "That the sensors are fitted to the real wheel and the calibration matches the tyre: "
        "the chain proves what was counted, not what the wheel did.",
        "Whether the signing key was copied off the device: on this demonstrator the key is a file; "
        "a production unit keeps it in a secure element.",
    ]
    if any(r["name"] == "BLOCKER_SUSPECT" and r["aux"] == 2 for r in recs):
        f["not_checked"].append("Distance while both feeds were silent cannot be measured: "
                                "those episodes are listed, without metres.")
    if not recs:
        return f
    last = recs[-1]
    f.update(records=len(recs), first_seq=recs[0]["seq"], last_seq=last["seq"], boots=last["boot_id"],
             version=last["version"], km=km(last["dist_mm"]), km_b=km(last["dist_b_mm"]),
             uncounted_m=round(cc.uncounted_mm(recs) / 1000, 1),
             witness_ahead_m=round((last["dist_b_mm"] - last["dist_mm"]) / 1000, 1),
             timeline=[[r["seq"], km(r["dist_mm"])] for r in recs])
    for r in recs:
        if r["name"] not in cc.EVENTS:
            continue
        e = {"seq": r["seq"], "boot": r["boot_id"], "km": km(r["dist_mm"]), "type": r["name"],
             "detail": cc.describe(r)}
        if r["name"] in ("BLOCKER_CLEAR", "SCALED_FEED_CLEAR") and not (r["name"] == "BLOCKER_CLEAR" and r["aux"] == 2):
            e["metres_not_counted"] = round(r["aux2"] / 1000, 1)
        if r["name"] == "TAMPER_ATTEMPT" and r["version"] >= 2:
            e["errno"] = r["aux2"] >> 48
        f["events"].append(e)
    counts = {}
    for e in f["events"]:
        counts[e["type"]] = counts.get(e["type"], 0) + 1
    f["event_counts"] = counts
    return f


# ---------------------------------------------------------------- html

VERDICT_STYLE = {  # status role, icon
    "VERIFIED": ("good", "&#10004;"), "TAMPERED": ("critical", "&#10006;"),
    "ROLLBACK": ("critical", "&#9888;"), "FORK": ("critical", "&#9888;"), "UNKNOWN KEY": ("critical", "&#9888;"),
}

CSS = """
:root{--surface:#ffffff;--ink:#1f1f1f;--muted:#5f5f5f;--grid:#e7e7e7;--line:#257de0;--card:#f6f6f6;
--good:#0aac23;--critical:#dc3c3d;--warning:#fbb315;--on-status:#ffffff}
@media (prefers-color-scheme: dark){:root{--surface:#191919;--ink:#ececec;--muted:#a8a8a8;--grid:#303030;
--line:#338ced;--card:#222222}}
*{box-sizing:border-box}body{margin:0;background:var(--surface);color:var(--ink);
font:16px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
main{max-width:760px;margin:0 auto;padding:20px 16px 40px}
h1{font-size:1.25rem;margin:0 0 4px}h2{font-size:1.05rem;margin:28px 0 8px}
.sub{color:var(--muted);font-size:.9rem;margin:0 0 16px}
.verdict{display:flex;gap:12px;align-items:center;border-radius:10px;padding:14px 16px;margin:12px 0}
.verdict .badge{font-weight:700;font-size:1.15rem;color:var(--on-status);border-radius:6px;padding:4px 10px;white-space:nowrap}
.good .badge{background:var(--good)}.critical .badge{background:var(--critical)}
.verdict p{margin:0}.verdict{background:var(--card)}
.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;margin:12px 0}
.fact{background:var(--card);border-radius:8px;padding:10px 12px}.fact b{display:block;font-size:1.3rem}
.fact span{color:var(--muted);font-size:.85rem}
ul.checks{list-style:none;padding:0;margin:0}ul.checks li{padding:4px 0 4px 26px;position:relative}
ul.checks li:before{position:absolute;left:0;font-weight:700}
li.ok:before{content:"\\2714";color:var(--good)}li.bad:before{content:"\\2716";color:var(--critical)}
li.no:before{content:"\\2013";color:var(--muted)}
table{width:100%;border-collapse:collapse;font-size:.9rem}th,td{text-align:left;padding:6px 6px;
border-bottom:1px solid var(--grid);vertical-align:top}th{color:var(--muted);font-weight:600}
td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.tag{display:inline-block;font-size:.75rem;font-weight:600;border-radius:4px;padding:1px 6px;white-space:nowrap}
.tag.critical{background:var(--critical);color:#fff}.tag.warning{background:var(--warning);color:#0b0b0b}
.tag.plain{border:1px solid var(--grid)}
svg text{fill:var(--muted);font-size:11px}.mono{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:.85rem;
overflow-wrap:anywhere}.scroll{overflow-x:auto}footer{color:var(--muted);font-size:.8rem;margin-top:28px}
"""


def _esc(s):
    return html.escape(str(s), quote=True)


def _tag(t):
    if t == "TAMPER_ATTEMPT":
        return '<span class="tag critical">&#10006; tamper</span>'
    if t in SERIOUS:
        return f'<span class="tag warning">&#9888; {_esc(t.lower().replace("_", " "))}</span>'
    return f'<span class="tag plain">{_esc(t.lower().replace("_", " "))}</span>'


def _chart(f):
    pts = f.get("timeline") or []
    if len(pts) < 2:
        return ""
    W, H, L, R, T, B = 700, 220, 52, 12, 12, 30
    x0, x1 = pts[0][0], pts[-1][0]
    y1 = max(p[1] for p in pts) or 1.0
    sx = lambda s: L + (s - x0) / max(1, x1 - x0) * (W - L - R)  # noqa: E731
    sy = lambda v: T + (1 - v / y1) * (H - T - B)  # noqa: E731
    grid = []
    for k in range(5):
        v = y1 * k / 4
        y = sy(v)
        grid.append(f'<line x1="{L}" x2="{W - R}" y1="{y:.1f}" y2="{y:.1f}" stroke="var(--grid)" stroke-width="1"/>'
                    f'<text x="{L - 6}" y="{y + 4:.1f}" text-anchor="end">{v:.2f}</text>')
    path = " ".join(f"{'M' if i == 0 else 'L'}{sx(s):.1f},{sy(v):.1f}" for i, (s, v) in enumerate(pts))
    marks = []
    for e in f["events"]:
        if e["type"] in SERIOUS or e["type"] in NOTICE:
            colour = "var(--critical)" if e["type"] == "TAMPER_ATTEMPT" else "var(--warning)" \
                if e["type"] in SERIOUS else "var(--muted)"
            x = sx(e["seq"])
            marks.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{H - B}" y2="{H - B + 6}" stroke="{colour}" '
                         f'stroke-width="2"><title>record {e["seq"]}: {_esc(e["type"])}, {e["km"]:.3f} km</title></line>')
    step = max(1, len(pts) // 60)
    hits = "".join(f'<circle cx="{sx(s):.1f}" cy="{sy(v):.1f}" r="6" fill="transparent">'
                   f'<title>record {s}: {v:.3f} km</title></circle>' for s, v in pts[::step])
    return (f'<div class="scroll"><svg viewBox="0 0 {W} {H}" width="100%" role="img" '
            f'aria-label="Odometer in km by record number, from {pts[0][1]:.3f} to {pts[-1][1]:.3f} km">'
            + "".join(grid) +
            f'<path d="{path}" fill="none" stroke="var(--line)" stroke-width="2" stroke-linejoin="round"/>'
            + "".join(marks) + hits +
            f'<text x="{L}" y="{H - 6}">record {x0}</text><text x="{W - R}" y="{H - 6}" text-anchor="end">'
            f'record {x1}</text></svg></div>'
            '<p class="sub">Odometer (km) by record number. Ticks under the axis: '
            '<span class="tag critical">&#10006; tamper</span> <span class="tag warning">&#9888; blocker, scaled feed, '
            'mismatch, counter reset</span> <span class="tag plain">power loss, gap</span>. '
            'The event table below lists the same records.</p>')


def render_html(f, explanation=None):
    role, icon = VERDICT_STYLE.get(f["verdict"], ("critical", "&#9888;"))
    reason = f.get("reason") or ("Every check below passed." if f["verdict"] == "VERIFIED" else "")
    regi = f.get("registry")
    tiles = []
    if "km" in f:
        tiles.append(("odometer", f'{f["km"]:.3f} km'))
    if f.get("uncounted_m"):
        tiles.append(("driven, not counted (signed episodes)", f'{f["uncounted_m"]:.1f} m'))
    if regi:
        tiles.append(("registry anchor", f'{regi["anchored_km"]:.3f} km'))
    if "records" in f:
        tiles.append(("records / boots", f'{f["records"]} / {f["boots"]}'))
    key_line = f'<p class="mono">Device {_esc(f["device_id"] or "unknown")}' + \
        (f' &middot; VIN {_esc(f["vin"])}' if f.get("vin") else "") + \
        f'<br>Signing key {_esc(f["key_fingerprint"] or "?")}'
    if f.get("enrolled_fingerprint"):
        same = f["key_fingerprint"] == f["enrolled_fingerprint"]
        key_line += f' &middot; {"matches" if same else "does NOT match"} the enrolled key {_esc(f["enrolled_fingerprint"])}'
    key_line += "</p>"

    checks = "".join(f'<li class="{"ok" if c["ok"] else "bad"}">{_esc(c["text"])}</li>' for c in f["checks"])
    nots = "".join(f'<li class="no">{_esc(t)}</li>' for t in f["not_checked"])
    rows = []
    for e in f["events"][:300]:
        extra = f' &middot; <b>{e["metres_not_counted"]:.1f} m not counted</b>' if "metres_not_counted" in e else ""
        rows.append(f'<tr><td class="num">{e["seq"]}</td><td class="num">{e["km"]:.3f}</td>'
                    f'<td>{_tag(e["type"])}<br>{_esc(e["detail"])}{extra}</td></tr>')
    more = len(f["events"]) - 300
    if more > 0:
        rows.append(f'<tr><td colspan="3">and {more} more events (see the full export)</td></tr>')
    events = ('<table><thead><tr><th>record</th><th>km</th><th>event</th></tr></thead><tbody>'
              + "".join(rows) + "</tbody></table>") if rows else "<p>No events: checkpoints only.</p>"
    if regi:
        when = dt.datetime.fromtimestamp(regi["anchored_time"], dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        regi_html = (f'<p>The registry anchored this car at <b>{regi["anchored_km"]:.3f} km</b> (record '
                     f'{regi["anchored_seq"]}, boot {regi["anchored_boot"]}) at {when}. Its check of this export: '
                     f'<b>{_esc(regi["classification"])}</b>' + (f' ({_esc(regi["detail"])})' if regi.get("detail") else "")
                     + ". The registry's own records decide this, not the car's ANCHORED entries.</p>")
    else:
        regi_html = "<p>No registry was consulted.</p>"
    expl = ""
    if explanation:
        if explanation.get("source") == "model":
            label = ("AI-generated explanation of the verified facts above "
                     f"({_esc(explanation.get('model') or 'local model')}, run offline; language "
                     f"{_esc(explanation.get('language', 'en'))}). Every number and record it cites was checked "
                     "against the facts. It does not decide the verdict.")
        else:
            label = ("Template explanation of the verified facts above (language "
                     f"{_esc(explanation.get('language', 'en'))}). The AI-generated text was not used: "
                     "it did not pass the fact check, or no model was run. It does not decide the verdict.")
        expl = ('<h2>Plain-language explanation</h2><p class="sub">' + label + '</p>'
                + "".join(f"<p>{_esc(p)}</p>" for p in explanation["paragraphs"]))
    generated = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Mileage certificate: {_esc(f["verdict"])}</title>
<style>{CSS}</style></head><body><main>
<h1>Mileage certificate</h1>
<p class="sub">Clockproof signed odometer history &middot; generated {generated} &middot; demonstrator, not a certified device</p>
<div class="verdict {role}"><span class="badge">{icon} {_esc(f["verdict"])}</span><p>{_esc(reason)}</p></div>
<div class="facts">{"".join(f'<div class="fact"><b>{_esc(v)}</b><span>{_esc(k)}</span></div>' for k, v in tiles)}</div>
{key_line}
{_chart(f)}
<h2>What was checked</h2><ul class="checks">{checks}</ul>
<h2>What this certificate cannot tell you</h2><ul class="checks">{nots}</ul>
<h2>Registry</h2>{regi_html}
{expl}
<h2>Events</h2>{events}
<footer>Check it yourself: <span class="mono">tools/cp-verify.py chain.bin key.pub</span> reproduces every
signature and link check with an independent implementation.</footer>
</main></body></html>
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("chain")
    ap.add_argument("--db", help="registry database (tools/cp-registry.py)")
    ap.add_argument("--pubkey", help="trusted public key file (32 bytes or hex)")
    ap.add_argument("--stale", type=int, default=120)
    ap.add_argument("-o", "--out", help="HTML file to write (default: stdout)")
    ap.add_argument("--json", action="store_true", help="print the extracted facts instead of HTML")
    a = ap.parse_args()
    with open(a.chain, "rb") as fh:
        data = fh.read()
    pk = None
    if a.pubkey:
        raw = open(a.pubkey, "rb").read()
        pk = raw if len(raw) == 32 else bytes.fromhex(raw.decode().strip())
    db = reg.open_db(a.db) if a.db else None
    f = facts(data, db, pk, a.stale)
    if a.json:
        out = json.dumps(f, indent=1)
    else:
        out = render_html(f)
    if a.out:
        with open(a.out, "w") as fh:
            fh.write(out)
        print(f"{f['verdict']}: wrote {a.out}", file=sys.stderr)
    else:
        print(out)
    return 0 if f["verdict"] == "VERIFIED" else 1


if __name__ == "__main__":
    sys.exit(main())
