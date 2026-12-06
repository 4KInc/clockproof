#!/usr/bin/env python3
"""Plain-language explanation of a verified chain, by a small local model, checked.

    cp-explain.py chain.bin [--db registry.sqlite] [--pubkey key.pub] [--lang de]
                  [--model build/models/Qwen3-4B-Q4_K_M.gguf] [--html cert.html] [--log FILE]

1. The verifier (cp-certificate.facts) decides the verdict and extracts the facts.
   The model never sees the chain, only those facts, each tagged with record seqs.
2. A local open-weight model (llama.cpp, run with --offline; this script makes no
   network calls) writes a few sentences, citing [seq N] for every statement.
3. A checker confirms every cited seq exists in the facts, every number in a
   sentence appears in a fact that sentence cites, the verdict word is the
   verifier's and no other verdict word appears. On any failure the model's text is
   discarded and a deterministic template summary is used. Both are logged.
4. The verdict shown on the certificate is always the verifier's; the explanation
   sits under it, labelled as AI-generated (or as the template, when it fell back).
"""
import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
_spec = importlib.util.spec_from_file_location("cpcert", os.path.join(HERE, "cp-certificate.py"))
cert = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cert)

DEFAULT_MODEL = os.path.join(REPO, "build", "models", "Qwen3-4B-Q4_K_M.gguf")
DEFAULT_LOG = os.path.join(REPO, "build", "explain", "explain-log.jsonl")
VERDICTS = ("VERIFIED", "TAMPERED", "ROLLBACK", "FORK", "UNKNOWN KEY")
LANGS = {"en": "English", "de": "German", "fr": "French", "pl": "Polish", "it": "Italian", "es": "Spanish",
         "nl": "Dutch", "pt": "Portuguese", "sv": "Swedish", "cs": "Czech", "ro": "Romanian"}
DECIMAL_COMMA = {"de", "fr", "pl", "it", "es", "nl", "pt", "sv", "cs", "ro"}
MAX_EVENT_FACTS = 30


# ---------------------------------------------------------------- facts for the model

def _span(seqs, n=6):
    seqs = sorted(set(seqs))
    return seqs if len(seqs) <= n else seqs[:n - 1] + [seqs[-1]]


def model_facts(f):
    """Flatten the verifier's facts into [{seq: [..], fact: text}], numbers as text, every fact tagged."""
    out = []

    def add(seqs, text, required=False):
        out.append({"seq": sorted(set(seqs)), "fact": text, **({"required": True} if required else {})})
    v = f["verdict"]
    last = f.get("last_seq")
    regi = f.get("registry")
    f = dict(f, reason=re.sub(r"\.\s+", "; ", (f.get("reason") or "").strip()).rstrip("."))  # one sentence
    if v == "TAMPERED":
        add([f.get("bad_seq", 0)], f"verdict TAMPERED: {f['reason']}", True)
    elif v == "ROLLBACK":
        add([last, regi["anchored_seq"]], f"verdict ROLLBACK: {f['reason']}", True)
    elif v == "FORK":
        add([regi["anchored_seq"]], f"verdict FORK: {f['reason']}", True)
    elif v == "UNKNOWN KEY":
        add([0], f"verdict UNKNOWN KEY: {f['reason']}", True)
    else:
        add([last], "verdict VERIFIED: every signature, link and chain rule checks out"
            + (f" up to record {last}" if last is not None else ""), True)
    if last is None:
        return out
    add([last], f"last record {last}: odometer {f['km']:.3f} km; {f['records']} records; {f['boots']} boots", True)
    if regi:
        a = regi["anchored_seq"]
        add([a], f"the registry anchored record {a} at {regi['anchored_km']:.3f} km")
        if v == "VERIFIED" and last > a:
            add([a, last], f"records {a + 1} to {last} are not yet seen by the registry: checked by signature only", True)
    elif v == "VERIFIED":
        add([last], "no registry was consulted, so this could be an older copy of the history", True)
    ev = f["events"]
    clears = [e for e in ev if "metres_not_counted" in e]
    if clears:
        add([e["seq"] for e in clears], f"total driven but not counted, over signed episodes: {f['uncounted_m']:.1f} m", True)
    tampers = [e for e in ev if e["type"] == "TAMPER_ATTEMPT"]
    if tampers:
        add([e["seq"] for e in tampers], f"{len(tampers)} attempts to write to the odometer were refused and signed", True)
    losses = [e for e in ev if e["type"] == "POWERLOSS"]
    if losses:
        add([e["seq"] for e in losses], f"{len(losses)} power losses (boot without a clean shutdown)")
    shown = 0
    for e in ev:
        if e["type"] not in ("BLOCKER_SUSPECT", "SCALED_FEED", "SENSOR_MISMATCH", "COUNTER_RESET"):
            continue
        if shown >= MAX_EVENT_FACTS:
            break
        text = f"record {e['seq']}: {e['type']} at {e['km']:.3f} km: {e['detail']}"
        if "metres_not_counted" in e:
            text += f"; {e['metres_not_counted']:.1f} m not counted"
        add([e["seq"]], text)
        shown += 1
    return out


# ---------------------------------------------------------------- checker

NUMBER_WORDS = {
    "en": "one two three four five six seven eight nine ten eleven twelve twenty thirty forty fifty hundred "
          "thousand dozen",
    "de": "eins zwei drei vier fünf sechs sieben acht neun zehn elf zwölf zwanzig dreißig hundert tausend",
    "fr": "deux trois quatre cinq six sept huit neuf dix onze douze vingt trente cent mille",
    "pl": "dwa dwie trzy cztery pięć sześć siedem osiem dziewięć dziesięć dwadzieścia sto tysiąc",
    "it": "due tre quattro cinque sei sette otto nove dieci undici dodici venti trenta cento mille",
    "es": "dos tres cuatro cinco seis siete ocho nueve diez once doce veinte treinta cien ciento mil",
}
EN_FUNCTION_WORDS = set("the and was were is are of to with this that from by has have been which there".split())
CITE = re.compile(r"\[seq\s*([0-9][0-9,\s]*)\]")
NUM = re.compile(r"(?<![\w.,])\d+(?:[.,   ]\d+)*")


def _values(token):
    """All values a written number may stand for (decimal point or comma, optional thousands groups)."""
    t = token.replace(" ", " ").replace(" ", " ").strip()
    vals = set()
    if re.fullmatch(r"\d{1,3}(?:[ ,.]\d{3})+", t):
        vals.add(float(re.sub(r"[ ,.]", "", t)))
    if " " in t:
        return vals or {float(x) for x in t.split() if x.isdigit()}
    for sep in (".", ","):
        parts = t.split(sep)
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            vals.add(float(parts[0] + "." + parts[1]))
    if t.isdigit():
        vals.add(float(t))
    return vals


def _fact_numbers(fact):
    nums = set()
    for tok in NUM.findall(fact["fact"]):
        nums |= _values(tok)
    return nums | {float(s) for s in fact["seq"]}


def _sentences(text):
    """Sentences, each carrying the citation that closes it (before or just after its full stop)."""
    chunks, pos = [], 0
    for m in CITE.finditer(text):
        end = m.end()
        while end < len(text) and text[end] in ".!?":
            end += 1
        chunks.append(text[pos:end])
        pos = end
    chunks.append(text[pos:])
    out = []
    for ch in chunks:
        parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", ch) if p.strip()]
        for p in parts:
            if out and not CITE.sub("", p).strip(" .!?") and not CITE.search(out[-1]):
                out[-1] += " " + p  # citation-only fragment closes the sentence before it
            else:
                out.append(p)
    return out


def check(text, facts, verdict, lang="en"):
    """Return a list of problems; empty means every seq and number is grounded."""
    errs = []
    if not text or not text.strip():
        return ["empty output"]
    if len(text) > 2000:
        errs.append(f"too long ({len(text)} characters)")
    known = set()
    for fa in facts:
        known |= set(fa["seq"])
    if verdict not in text:
        errs.append(f"verdict word {verdict} missing")
    for other in VERDICTS:
        if other != verdict and other in text:
            errs.append(f"other verdict word {other} used")
    words = re.findall(r"[^\W\d_]+", CITE.sub(" ", text).lower())
    banned = set(NUMBER_WORDS["en"].split()) | set(NUMBER_WORDS.get(lang, "").split())
    spelled = sorted(set(w for w in words if w in banned))
    if spelled:
        errs.append(f"numbers written as words, which cannot be checked: {', '.join(spelled)}")
    if lang != "en" and words:
        share = sum(w in EN_FUNCTION_WORDS for w in words) / len(words)
        if share > 0.12:
            errs.append(f"not written in the requested language {lang} ({share:.0%} English function words)")
    all_cites = set()
    for i, s in enumerate(_sentences(text), 1):
        cites = set()
        for m in CITE.finditer(s):
            for n in re.split(r"[,\s]+", m.group(1).strip()):
                if n:
                    cites.add(int(n))
        all_cites |= cites
        if not cites:
            errs.append(f"sentence {i} has no [seq N] citation: {s[:80]!r}")
            continue
        bad = cites - known
        if bad:
            errs.append(f"sentence {i} cites seq {sorted(bad)}, not in the facts")
        allowed = set(float(c) for c in cites)
        for fa in facts:
            if cites & set(fa["seq"]):
                allowed |= _fact_numbers(fa)
        for tok in NUM.findall(CITE.sub(" ", s)):
            if not (_values(tok) & allowed):
                errs.append(f"sentence {i}: number {tok!r} is not in any fact it cites")
    for fa in facts:
        if fa.get("required") and not (set(fa["seq"]) & all_cites):
            errs.append(f"required fact not covered: {fa['fact'][:70]!r}")
    return errs


# ---------------------------------------------------------------- deterministic template

T = {
    "en": {
        "VERIFIED": "Verdict VERIFIED: every signature, link and chain rule checks out up to record {last} [seq {last}].",
        "TAMPERED": "Verdict TAMPERED: record {bad} fails verification, so nothing from that record on can be trusted [seq {bad}].",
        "ROLLBACK": "Verdict ROLLBACK: the registry has already anchored record {a} at {akm} km, but this copy ends at record {last}, so it is an older copy [seq {last}, {a}].",
        "FORK": "Verdict FORK: this history differs from the one the registry anchored up to record {a} [seq {a}].",
        "UNKNOWN KEY": "Verdict UNKNOWN KEY: the records are signed with a key that is not the one enrolled for this car [seq 0].",
        "odo": "The last record, {last}, shows {km} km [seq {last}].",
        "pending": "The registry vouches for the history up to record {a}; records {a1} to {last} are checked by signature only [seq {a}, {last}].",
        "anchored": "The registry anchored record {a} at {akm} km [seq {a}].",
        "noreg": "No registry was consulted, so this could be an older copy of the history [seq {last}].",
        "uncounted": "In signed episodes, {m} m were driven but not counted [seq {seqs}].",
        "tamper": "Attempts to write to the odometer, refused and signed: {n} [seq {seqs}].",
        "power": "Power losses recorded: {n} [seq {seqs}].",
    },
    "de": {
        "VERIFIED": "Ergebnis VERIFIED: Jede Signatur, jede Verkettung und jede Kettenregel ist bis Datensatz {last} in Ordnung [seq {last}].",
        "TAMPERED": "Ergebnis TAMPERED: Datensatz {bad} besteht die Prüfung nicht, daher ist ab diesem Datensatz nichts vertrauenswürdig [seq {bad}].",
        "ROLLBACK": "Ergebnis ROLLBACK: Das Register hat bereits Datensatz {a} bei {akm} km verankert, diese Kopie endet aber bei Datensatz {last}; sie ist eine ältere Kopie [seq {last}, {a}].",
        "FORK": "Ergebnis FORK: Diese Historie weicht von der ab, die das Register bis Datensatz {a} verankert hat [seq {a}].",
        "UNKNOWN KEY": "Ergebnis UNKNOWN KEY: Die Datensätze sind mit einem Schlüssel signiert, der nicht für dieses Fahrzeug registriert ist [seq 0].",
        "odo": "Der letzte Datensatz, {last}, zeigt {km} km [seq {last}].",
        "pending": "Das Register bestätigt die Historie bis Datensatz {a}; die Datensätze {a1} bis {last} sind nur per Signatur geprüft [seq {a}, {last}].",
        "anchored": "Das Register hat Datensatz {a} bei {akm} km verankert [seq {a}].",
        "noreg": "Es wurde kein Register abgefragt, daher könnte dies eine ältere Kopie der Historie sein [seq {last}].",
        "uncounted": "In signierten Episoden wurden {m} m gefahren, aber nicht gezählt [seq {seqs}].",
        "tamper": "Abgewiesene und signierte Schreibversuche auf den Kilometerstand: {n} [seq {seqs}].",
        "power": "Verzeichnete Stromausfälle: {n} [seq {seqs}].",
    },
    "fr": {
        "VERIFIED": "Verdict VERIFIED : chaque signature, chaque lien et chaque règle de la chaîne sont valides jusqu'à l'enregistrement {last} [seq {last}].",
        "TAMPERED": "Verdict TAMPERED : l'enregistrement {bad} échoue à la vérification ; rien à partir de cet enregistrement n'est fiable [seq {bad}].",
        "ROLLBACK": "Verdict ROLLBACK : le registre a déjà ancré l'enregistrement {a} à {akm} km, mais cette copie s'arrête à l'enregistrement {last} ; c'est une copie plus ancienne [seq {last}, {a}].",
        "FORK": "Verdict FORK : cet historique diffère de celui que le registre a ancré jusqu'à l'enregistrement {a} [seq {a}].",
        "UNKNOWN KEY": "Verdict UNKNOWN KEY : les enregistrements sont signés avec une clé qui n'est pas celle enregistrée pour ce véhicule [seq 0].",
        "odo": "Le dernier enregistrement, {last}, indique {km} km [seq {last}].",
        "pending": "Le registre garantit l'historique jusqu'à l'enregistrement {a} ; les enregistrements {a1} à {last} ne sont vérifiés que par leur signature [seq {a}, {last}].",
        "anchored": "Le registre a ancré l'enregistrement {a} à {akm} km [seq {a}].",
        "noreg": "Aucun registre n'a été consulté ; il pourrait donc s'agir d'une copie plus ancienne de l'historique [seq {last}].",
        "uncounted": "Lors d'épisodes signés, {m} m ont été parcourus sans être comptés [seq {seqs}].",
        "tamper": "Tentatives d'écriture dans le compteur, refusées et signées : {n} [seq {seqs}].",
        "power": "Coupures d'alimentation enregistrées : {n} [seq {seqs}].",
    },
    "pl": {
        "VERIFIED": "Werdykt VERIFIED: każdy podpis, każde powiązanie i każda reguła łańcucha są poprawne aż do rekordu {last} [seq {last}].",
        "TAMPERED": "Werdykt TAMPERED: rekord {bad} nie przechodzi weryfikacji, więc od tego rekordu nic nie jest wiarygodne [seq {bad}].",
        "ROLLBACK": "Werdykt ROLLBACK: rejestr zakotwiczył już rekord {a} przy {akm} km, a ta kopia kończy się na rekordzie {last}; to starsza kopia [seq {last}, {a}].",
        "FORK": "Werdykt FORK: ta historia różni się od tej, którą rejestr zakotwiczył do rekordu {a} [seq {a}].",
        "UNKNOWN KEY": "Werdykt UNKNOWN KEY: rekordy są podpisane kluczem, który nie jest kluczem zarejestrowanym dla tego pojazdu [seq 0].",
        "odo": "Ostatni rekord, {last}, wskazuje {km} km [seq {last}].",
        "pending": "Rejestr poświadcza historię do rekordu {a}; rekordy od {a1} do {last} są sprawdzone tylko podpisem [seq {a}, {last}].",
        "anchored": "Rejestr zakotwiczył rekord {a} przy {akm} km [seq {a}].",
        "noreg": "Nie sprawdzono w rejestrze, więc może to być starsza kopia historii [seq {last}].",
        "uncounted": "W podpisanych epizodach przejechano {m} m, których nie zliczono [seq {seqs}].",
        "tamper": "Liczba odrzuconych i podpisanych prób zapisu licznika: {n} [seq {seqs}].",
        "power": "Liczba zarejestrowanych utrat zasilania: {n} [seq {seqs}].",
    },
    "it": {
        "VERIFIED": "Esito VERIFIED: ogni firma, ogni collegamento e ogni regola della catena sono validi fino al record {last} [seq {last}].",
        "TAMPERED": "Esito TAMPERED: il record {bad} non supera la verifica, quindi nulla da quel record in poi è affidabile [seq {bad}].",
        "ROLLBACK": "Esito ROLLBACK: il registro ha già ancorato il record {a} a {akm} km, ma questa copia termina al record {last}; è una copia più vecchia [seq {last}, {a}].",
        "FORK": "Esito FORK: questa cronologia differisce da quella che il registro ha ancorato fino al record {a} [seq {a}].",
        "UNKNOWN KEY": "Esito UNKNOWN KEY: i record sono firmati con una chiave diversa da quella registrata per questo veicolo [seq 0].",
        "odo": "L'ultimo record, {last}, indica {km} km [seq {last}].",
        "pending": "Il registro garantisce la cronologia fino al record {a}; i record da {a1} a {last} sono verificati solo tramite firma [seq {a}, {last}].",
        "anchored": "Il registro ha ancorato il record {a} a {akm} km [seq {a}].",
        "noreg": "Non è stato consultato alcun registro, quindi potrebbe trattarsi di una copia più vecchia della cronologia [seq {last}].",
        "uncounted": "In episodi firmati sono stati percorsi {m} m senza essere conteggiati [seq {seqs}].",
        "tamper": "Tentativi di scrittura sul contachilometri, rifiutati e firmati: {n} [seq {seqs}].",
        "power": "Interruzioni di alimentazione registrate: {n} [seq {seqs}].",
    },
    "es": {
        "VERIFIED": "Veredicto VERIFIED: cada firma, cada enlace y cada regla de la cadena son correctos hasta el registro {last} [seq {last}].",
        "TAMPERED": "Veredicto TAMPERED: el registro {bad} no supera la verificación, así que nada desde ese registro es fiable [seq {bad}].",
        "ROLLBACK": "Veredicto ROLLBACK: el registro central ya ancló el registro {a} con {akm} km, pero esta copia termina en el registro {last}; es una copia más antigua [seq {last}, {a}].",
        "FORK": "Veredicto FORK: este historial difiere del que el registro central ancló hasta el registro {a} [seq {a}].",
        "UNKNOWN KEY": "Veredicto UNKNOWN KEY: los registros están firmados con una clave que no es la inscrita para este vehículo [seq 0].",
        "odo": "El último registro, {last}, muestra {km} km [seq {last}].",
        "pending": "El registro central avala el historial hasta el registro {a}; los registros {a1} a {last} solo se comprueban por su firma [seq {a}, {last}].",
        "anchored": "El registro central ancló el registro {a} con {akm} km [seq {a}].",
        "noreg": "No se consultó ningún registro central, así que podría ser una copia más antigua del historial [seq {last}].",
        "uncounted": "En episodios firmados se recorrieron {m} m sin contarlos [seq {seqs}].",
        "tamper": "Intentos de escribir en el cuentakilómetros, rechazados y firmados: {n} [seq {seqs}].",
        "power": "Cortes de alimentación registrados: {n} [seq {seqs}].",
    },
}


def template(f, lang="en"):
    t = T.get(lang, T["en"])
    dec = (lambda x, n: f"{x:.{n}f}".replace(".", ",")) if lang in DECIMAL_COMMA and lang in T else \
          (lambda x, n: f"{x:.{n}f}")
    seqs = lambda es: ", ".join(str(s) for s in _span([e["seq"] for e in es]))  # noqa: E731
    v, last, regi = f["verdict"], f.get("last_seq"), f.get("registry")
    out = []
    a = regi["anchored_seq"] if regi else None
    akm = dec(regi["anchored_km"], 3) if regi else None
    out.append(t[v].format(last=last if last is not None else 0, bad=f.get("bad_seq", 0), a=a, akm=akm))
    if last is None:
        return " ".join(out)
    out.append(t["odo"].format(last=last, km=dec(f["km"], 3)))
    if v == "VERIFIED":
        if regi and last > a:
            out.append(t["pending"].format(a=a, a1=a + 1, last=last))
        elif regi:
            out.append(t["anchored"].format(a=a, akm=akm))
        else:
            out.append(t["noreg"].format(last=last))
    ev = f["events"]
    clears = [e for e in ev if "metres_not_counted" in e]
    if clears:
        out.append(t["uncounted"].format(m=dec(f["uncounted_m"], 1), seqs=seqs(clears)))
    tampers = [e for e in ev if e["type"] == "TAMPER_ATTEMPT"]
    if tampers:
        out.append(t["tamper"].format(n=len(tampers), seqs=seqs(tampers)))
    losses = [e for e in ev if e["type"] == "POWERLOSS"]
    if losses:
        out.append(t["power"].format(n=len(losses), seqs=seqs(losses)))
    return " ".join(out)


# ---------------------------------------------------------------- model

EXAMPLE = {  # a fixed, made-up result used only to show the model the expected form
    "verdict": "VERIFIED", "last_seq": 120, "km": 12.345, "records": 121, "boots": 4,
    "registry": {"anchored_seq": 100, "anchored_km": 10.5}, "uncounted_m": 15.2,
    "events": [
        {"seq": 40, "type": "BLOCKER_SUSPECT", "km": 3.2, "detail": "A stopped, B moving"},
        {"seq": 41, "type": "BLOCKER_CLEAR", "km": 3.21, "detail": "episode over", "metres_not_counted": 15.2},
        {"seq": 60, "type": "TAMPER_ATTEMPT", "km": 5.0, "detail": "uid 1000 tried write: refused with EPERM"},
    ],
}


def _fact_lines(facts):
    return "\n".join(f"- [seq {', '.join(str(s) for s in fa['seq'])}]{' REQUIRED' if fa.get('required') else ''} "
                     f"{fa['fact']}" for fa in facts)


def prompt_for(facts, verdict, lang):
    name = LANGS.get(lang, lang)
    system = (
        "You explain the result of a vehicle odometer verification to a used-car buyer, in plain words. "
        "Use ONLY the facts provided. Write one sentence for each fact marked REQUIRED, in the order given, "
        "then at most one sentence about another fact, then stop. "
        "End every sentence with the record numbers it relies on, exactly as [seq N] or [seq N, M], before "
        "the full stop, citing only seq numbers listed with that fact. "
        "Copy numbers exactly as written in the facts, always as digits (never spelled out), without "
        "thousands separators; never calculate, round or invent a number. "
        "Report plainly: never judge whether an event matters, never say a problem was resolved or harmless. "
        f"The first sentence starts with the word for 'Verdict' in {name}, then {verdict} in English capitals. "
        "Never write any other of these words: " + ", ".join(VERDICTS) + ". "
        f"Write entirely in {name}, not in English unless {name} is English."
    )
    ex_lang = lang if lang in T else "en"
    ex = EXAMPLE
    user = (f"Example facts:\n{_fact_lines(model_facts(ex))}\n\nExample answer in {LANGS[ex_lang]}:\n"
            f"{template(ex, ex_lang)}\n\n"
            f"Now the real facts:\n{_fact_lines(facts)}\n\nAnswer in {name}:")
    # Qwen3 chat format, with an empty thinking block so the model answers directly.
    return (f"<|im_start|>system\n{system}<|im_end|>\n<|im_start|>user\n{user}<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n")


def llama_generate(prompt, model, n_predict=400, seed=0):
    exe = shutil.which("llama-completion")
    if not exe:
        raise RuntimeError("llama-completion (llama.cpp) not found on PATH")
    if not os.path.exists(model):
        raise RuntimeError(f"model file not found: {model}")
    r = subprocess.run([exe, "-m", model, "-p", prompt, "-n", str(n_predict), "--temp", "0", "--seed", str(seed),
                        "-c", "4096", "-no-cnv", "--no-display-prompt", "--offline"],
                       capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"llama-completion exited {r.returncode}: {r.stderr.strip()[-300:]}")
    return r.stdout.replace("[end of text]", "").replace("<|im_end|>", "").strip()


def model_info(model):
    info = {"file": os.path.basename(model)}
    try:
        info["bytes"] = os.path.getsize(model)
    except OSError:
        pass
    return info


# ---------------------------------------------------------------- explain

def explain(f, lang="en", model=DEFAULT_MODEL, generate=None, log=DEFAULT_LOG):
    """Return {paragraphs, source, language, ...}; source is 'model' or 'template'."""
    facts = model_facts(f)
    tmpl = template(f, lang)
    rec = {"time": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "verdict": f["verdict"],
           "language": lang, "model": model_info(model) if generate is None else {"file": "injected"},
           "facts": facts, "template": tmpl}
    gen = generate or (lambda p: llama_generate(p, model))
    try:
        prompt = prompt_for(facts, f["verdict"], lang)
        rec["prompt_sha256"] = hashlib.sha256(prompt.encode()).hexdigest()
        out = gen(prompt)
        rec["model_output"] = out
        errs = check(out, facts, f["verdict"], lang)
    except Exception as e:  # noqa: BLE001 - any failure falls back to the template
        out, errs = None, [f"model not run: {e}"]
    rec["check_errors"] = errs
    rec["source"] = "template" if errs else "model"
    if log:
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, "a") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    text = tmpl if errs else out
    return {"paragraphs": [text], "source": rec["source"], "language": lang, "check_errors": errs,
            "model": rec["model"].get("file"), "template": tmpl, "model_output": out}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("chain")
    ap.add_argument("--db")
    ap.add_argument("--pubkey")
    ap.add_argument("--stale", type=int, default=120)
    ap.add_argument("--lang", default="en", help="en, de, fr, pl, it, es (template); others model-only")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--html", help="also write the certificate with the explanation")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    data = open(a.chain, "rb").read()
    pk = None
    if a.pubkey:
        raw = open(a.pubkey, "rb").read()
        pk = raw if len(raw) == 32 else bytes.fromhex(raw.decode().strip())
    db = cert.reg.open_db(a.db) if a.db else None
    f = cert.facts(data, db, pk, a.stale)
    ex = explain(f, a.lang, a.model, log=a.log)
    if a.json:
        print(json.dumps(ex, indent=1, ensure_ascii=False))
    else:
        print(f"verdict (verifier): {f['verdict']}")
        print(f"explanation ({ex['source']}, {a.lang}):")
        print(ex["paragraphs"][0])
        for e in ex["check_errors"]:
            print(f"  check: {e}", file=sys.stderr)
    if a.html:
        with open(a.html, "w") as fh:
            fh.write(cert.render_html(f, ex))
        print(f"wrote {a.html}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
