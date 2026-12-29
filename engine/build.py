#!/usr/bin/env python3
"""Buduje strony planów wszystkich szkół z szkoly.json.

Dla każdej szkoły (folder <id>/):
  data/plan.json        – stan: cur (plan aktualny), next (plan przyszły albo null), stand (data zmiany),
  nauczyciele.txt       – nazwiska wpisane ręcznie / ze zgłoszeń (nadpisują nazwiska podane przez szkołę),
  data/brak-nazwisk.json – skróty bez nazwiska (dla panelu),
  index.html, manifest.webmanifest – strona planu.
Raporty dla automatu (powiadomienia): .out/<id>-blad.md, .out/<id>-nowy-plan.md.
Użycie: build.py [id ...]   (bez argumentów – wszystkie szkoły; --bez-pobierania – tylko przebudowa stron)
Kod wyjścia: 0 – OK, 2 – co najmniej jedna szkoła niedostępna (strony i tak są budowane).
"""
import datetime
import json
import re
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import parsers  # noqa: E402

ENGINE = Path(__file__).resolve().parent
ROOT = ENGINE.parent
OUT = ROOT / ".out"
SITE = "https://pieterekxd123.github.io/Plany-Lekcji/"


def schools():
    return json.loads((ROOT / "szkoly.json").read_text(encoding="utf-8"))


# ---------- porównywanie i stan ----------
def lessons(p):
    """Zbiór lekcji niezależny od kolejności przedmiotów – do porównywania planów."""
    if not p:
        return None
    out = set()
    for x in (p["raw"].split(";") if p["raw"] else []):
        f = (x.split("|") + ["", ""])[:7]
        out.add((p["cl"][int(f[0])], f[1], p["subj"][int(f[2])], *f[3:]))
    return (frozenset(out), tuple(p["hrs"]))


def teacher_subjects(p, group_t=None):
    res = {}
    for x in (p["raw"].split(";") if p["raw"] else []):
        f = (x.split("|") + ["", ""])[:7]
        base = re.sub(r"-\d/\d$", "", p["subj"][int(f[2])])
        n = f[3] or (group_t or {}).get(base, "") if f[5] else f[3]
        if n:
            res.setdefault(n, set()).add(base)
    return res


def load_names(folder):
    tn = {}
    f = folder / "nauczyciele.txt"
    if not f.exists():
        return tn
    for ln in f.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        if k.strip() and v.strip():
            tn[k.strip()] = v.strip()
    return tn


def load_sprzeciwy(folder):
    """Kody nauczycieli objętych sprzeciwem RODO – ich nazwisko nie jest pokazywane (niezależnie od źródła)."""
    f = folder / "data" / "sprzeciwy.json"
    if not f.exists():
        return []
    try:
        return [str(c) for c in json.loads(f.read_text(encoding="utf-8"))]
    except Exception:
        return []


def all_names(folder, state):
    tn = {}
    for p in (state.get("cur"), state.get("next")):
        if p:
            tn.update(p.get("tn") or {})
    tn.update(load_names(folder))
    return tn


def update(state, plans, today):
    """plans – wersje pobrane ze szkoły (albo None). Zwraca (czy_zmieniono, opisy)."""
    t = today.isoformat()
    notes, changed = [], False
    nxt = state.get("next")
    if nxt and nxt.get("from") and nxt["from"] <= t:
        state["cur"], state["next"] = nxt, None
        changed = True
        notes.append(f"Plan od {nxt['valid']} stał się aktualnym.")
    if not plans:
        return changed, notes
    now = [p for p in plans if not p["from"] or p["from"] <= t]
    fut = sorted([p for p in plans if p["from"] and p["from"] > t], key=lambda p: p["from"])
    cand = now[-1] if now else None
    new_next = fut[0] if fut else None
    if cand:
        if not state.get("cur") or lessons(cand) != lessons(state["cur"]):
            if not new_next and state.get("next") and lessons(cand) == lessons(state["next"]):
                notes.append(f"Plan od {state['next']['valid']} stał się aktualnym.")
            else:
                notes.append(f"Plan zaktualizowany (obowiązuje od {cand['valid']}).")
            state["cur"] = cand
            changed = True
        elif cand["valid"] != state["cur"]["valid"] or cand.get("tn") != state["cur"].get("tn"):
            state["cur"].update(valid=cand["valid"], **{"from": cand["from"]}, tn=cand.get("tn", {}))
            changed = True
    if new_next:
        old = state.get("next")
        if lessons(new_next) != lessons(old) or (old or {}).get("valid") != new_next["valid"]:
            state["next"] = new_next
            changed = True
            notes.append(f"NOWY plan od {new_next['valid']}")
    elif state.get("next") and cand:
        state["next"] = None
        changed = True
        notes.append("Szkoła nie pokazuje już planu przyszłego – usunięto go.")
    return changed, notes


# ---------- strony ----------
def jsdump(o):
    return json.dumps(o, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def render_school(cfg, state, tn):
    tpl = (ENGINE / "template.html").read_text(encoding="utf-8")
    c = {k: cfg.get(k) for k in ("id", "nazwa", "rzym", "pelna", "strona", "sale")}
    c["grupy"] = cfg.get("grupy", {})
    c["url"] = SITE + cfg["id"] + "/"
    c["szkoly"] = [{"id": x["id"], "nazwa": x["nazwa"]} for x in schools()]
    out = tpl.replace("__DATA__", jsdump({"cur": state["cur"], "next": state.get("next")}))
    out = out.replace("__TN__", jsdump(tn)).replace("__CFG__", jsdump(c))
    out = out.replace("__NAZWA__", cfg["nazwa"]).replace("__RZYM__", cfg["rzym"])
    return out.replace("__STAND__", state.get("stand", "—"))


def manifest(cfg):
    return json.dumps({
        "name": f"Plan lekcji {cfg['nazwa']}", "short_name": f"Plan {cfg['rzym']}",
        "id": "./", "start_url": "./", "scope": "./", "display": "standalone",
        "background_color": "#ffffff", "theme_color": "#111111", "lang": "pl",
        "icons": [{"src": "icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "icon-512.png", "sizes": "512x512", "type": "image/png"},
                  {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}],
    }, ensure_ascii=False, indent=1)


def write_if_changed(path, text):
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
        return True
    return False


def render_home(all_cfg):
    tpl = (ENGINE / "start.html").read_text(encoding="utf-8")
    info = []
    for c in all_cfg:
        st = json.loads((ROOT / c["id"] / "data" / "plan.json").read_text(encoding="utf-8")) \
            if (ROOT / c["id"] / "data" / "plan.json").exists() else {}
        info.append({"id": c["id"], "nazwa": c["nazwa"], "rzym": c["rzym"], "pelna": c["pelna"],
                     "ok": bool(st.get("cur"))})
    write_if_changed(ROOT / "index.html", tpl.replace("__SZKOLY__", jsdump(info)))


def process(cfg, today, fetch=True):
    folder = ROOT / cfg["id"]
    (folder / "data").mkdir(parents=True, exist_ok=True)
    sf = folder / "data" / "plan.json"
    state = json.loads(sf.read_text(encoding="utf-8")) if sf.exists() else {"stand": "—", "cur": None, "next": None}
    code, plans = 0, None
    if fetch:
        try:
            plans = parsers.parser(cfg["format"])({**cfg, "_dir": folder})
            p = plans[-1]
            print(f"[{cfg['id']}] pobrano: {len(p['cl'])} klas, {len(p['raw'].split(';'))} lekcji, "
                  f"{len(p['hrs'])} godzin, wersji: {len(plans)}")
            (OUT / f"{cfg['id']}-ok").write_text("ok", encoding="utf-8")
            if (folder / "data" / "bledy.txt").exists():
                (folder / "data" / "bledy.txt").unlink()
        except Exception as e:
            traceback.print_exc()
            print(f"[{cfg['id']}] Nie udało się pobrać planu: {e}")
            bf = folder / "data" / "bledy.txt"
            n = (int(bf.read_text()) if bf.exists() else 0) + 1
            bf.write_text(str(n), encoding="utf-8")
            code = 2
            if n >= 2:   # pojedyncza awaria (np. chwilowy problem z siecią) – powiadomienie dopiero, gdy się powtórzy
                (OUT / f"{cfg['id']}-blad.md").write_text(
                f"Automat nie mógł pobrać lub odczytać planu **{cfg['nazwa']}** ({today.isoformat()}).\n\n"
                f"Błąd: `{e}`\n\nŹródło: {cfg['strona']}\n\nNie udało się {n} razy z rzędu. Jeśli powtarza się kilka dni, "
                f"szkoła mogła zmienić adres lub format planu.", encoding="utf-8")
    changed, notes = update(state, plans, today)
    if changed:
        state["stand"] = parsers.pl_date(today)
        sf.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    for n in notes:
        print(f"[{cfg['id']}] {n}")
    if any(n.startswith("NOWY plan") for n in notes):
        nx = state["next"]
        (OUT / f"{cfg['id']}-nowy-plan.md").write_text(
            f"{cfg['nazwa']}: na stronie szkoły pojawił się nowy plan lekcji, który obowiązuje od **{nx['valid']}**.\n\n"
            f"Na stronie planu jest przełącznik „NOWY plan”; od tej daty nowy plan sam stanie się aktualnym.",
            encoding="utf-8")
    if not state.get("cur"):
        print(f"[{cfg['id']}] brak planu – strona nie powstaje")
        return code
    auto_tn = {}
    for p in (state.get("cur"), state.get("next")):
        if p:
            auto_tn.update(p.get("tn") or {})
    manual_tn = load_names(folder)
    supp = set(load_sprzeciwy(folder))
    tn = {**auto_tn, **manual_tn}
    for c in supp:            # sprzeciw RODO: nazwisko nie pojawia się na stronie, z żadnego źródła
        tn.pop(c, None)
    # lista nauczycieli dla panelu (te nazwiska i tak są publiczne na stronie; objęci sprzeciwem – bez nazwiska)
    naucz = []
    for c in sorted(set(auto_tn) | set(manual_tn) | supp):
        if c in supp:
            naucz.append({"skrot": c, "sprzeciw": True})
        else:
            naucz.append({"skrot": c, "nazwisko": manual_tn.get(c) or auto_tn.get(c),
                          "zrodlo": "reczne" if c in manual_tn else "auto"})
    write_if_changed(folder / "data" / "nauczyciele.json", json.dumps(naucz, ensure_ascii=False, indent=1))
    missing = {}
    for p in (state["cur"], state.get("next")):
        if p:
            for c, subs in teacher_subjects(p, cfg.get("grupy")).items():
                if c not in tn and c not in supp:   # objętych sprzeciwem nie zgłaszamy jako „brak nazwiska”
                    missing.setdefault(c, set()).update(subs)
    write_if_changed(folder / "data" / "brak-nazwisk.json", json.dumps(
        [{"skrot": c, "przedmioty": sorted(s)} for c, s in sorted(missing.items())], ensure_ascii=False, indent=1))
    for f, empty in (("zgloszenia.json", {"od": 0, "dec_od": 0, "historia": []}), ("do-sprawdzenia.json", [])):
        if not (folder / "data" / f).exists():
            (folder / "data" / f).write_text(json.dumps(empty), encoding="utf-8")
    if write_if_changed(folder / "index.html", render_school(cfg, state, tn)):
        print(f"[{cfg['id']}] index.html zaktualizowany")
    write_if_changed(folder / "manifest.webmanifest", manifest(cfg))
    return code


def main():
    today = datetime.date.today()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    fetch = "--bez-pobierania" not in sys.argv
    OUT.mkdir(exist_ok=True)
    if fetch:
        for f in OUT.glob("*"):
            f.unlink()
    all_cfg = schools()
    code = 0
    for cfg in all_cfg:
        if args and cfg["id"] not in args:
            if not (ROOT / cfg["id"] / "data" / "plan.json").exists():
                continue
            process(cfg, today, fetch=False)
            continue
        code = max(code, process(cfg, today, fetch))
    render_home(all_cfg)
    return code


if __name__ == "__main__":
    sys.exit(main())
