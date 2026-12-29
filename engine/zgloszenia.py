#!/usr/bin/env python3
"""Codzienna analiza zgłoszeń nazwisk nauczycieli dla wszystkich szkół (formularz na stronach planów, bez logowania).

Zgłoszenia przyjmuje wspólny Cloudflare Worker (API). Każde zgłoszenie ma pole „szkola”. Skrypt ocenia je:
  • odrzucone  – żart / wulgaryzm / skrót, którego nie ma w planie tej szkoły / nic się nie zgadza,
  • do sprawdzenia – wszystko inne (w tym mocni kandydaci) → <szkoła>/data/do-sprawdzenia.json; zatwierdza człowiek w panelu admin.html.
Decyzje z panelu zapisuje Worker; ten skrypt (w nocy z --decyzje) wprowadza je do <szkoła>/nauczyciele.txt.
Analiza nowych zgłoszeń: codziennie ok. 14:00 (--zgloszenia). Bez opcji – oba kroki.
"""
import datetime
import json
import re
import sys
import unicodedata
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build  # noqa: E402  (schools, teacher_subjects, all_names)

API = "https://plan-lo13-zgloszenia.piotr-piec.workers.dev"
ROOT = Path(__file__).resolve().parent.parent

BAD = ["kurw", "chuj", "huj", "pizd", "jeba", "jebi", "pierdol", "cipa", "kutas", "fiut", "szmat", "cwel",
       "pedal", "gown", "sraj", "dupa", "dupek", "debil", "idiot", "kretyn", "penis", "sex", "seks", "xd",
       "lol", "hitler", "stalin", "putin", "nigg", "fuck", "shit", "bitch", "asd", "qwe", "test"]
NAME_RE = re.compile(r"^[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźżäöüßéèáàíóú'’]+(?:[- ][A-ZĄĆĘŁŃÓŚŹŻa-ząćęłńóśźż][a-ząćęłńóśźżäöüßéèáàíóú'’]+)*$")
# słowa-klucze przedmiotów (po złożeniu do małych liter bez ogonków)
STEMS = {
    "j.angielski": ["angiel", "ang"], "j.niemiecki": ["niemie", "niem"], "j.polski": ["polsk", "pol"],
    "j.francuski": ["franc"], "j.hiszpański": ["hiszp"], "j.rosyjski": ["rosyj", "ros"],
    "matematyka": ["mat"], "fizyka": ["fiz"], "chemia": ["chem"], "biologia": ["biol"], "geografia": ["geog"],
    "historia": ["hist"], "WOS": ["wos", "wiedza o spol"], "informatyka": ["inf"], "WF": ["wf", "w-f", "wych", "fizyczn", "sport"],
    "religia": ["relig", "katech"], "etyka": ["etyk"], "muzyka": ["muz"], "EdB": ["edb", "bezpiecz"],
    "EZ": ["zdrow", "ez"], "EO": ["eo", "obywat"], "BiZ": ["biz", "zarzadz"], "D_Zaw.": ["doradz", "zawod"],
    "rys.arch.": ["rysun", "arch"], "w_plast.": ["plast"], "w_dziennik": ["dzienn"], "w_medial.": ["medial", "media"],
}


def stems(s):
    """Słowa-klucze przedmiotu: ze słownika (skróty LO XIII) albo z nazwy („Język angielski” → „angie”)."""
    if s in STEMS:
        return STEMS[s]
    f = re.sub(r"\(.*?\)|\b(dd|rozszerzenie|lab|rozsz\.?)\b", " ", fold(s).replace("_", " "))
    words = [w for w in re.split(r"[^a-z]+", f) if len(w) > 2 and w not in ("jezyk", "zajecia", "elementami", "nauk")]
    out = [w[:4] for w in words[:2]]
    if re.search(r"wychowanie fizyczne|^wf", f):
        out += ["wf", "w-f", "fizyczn", "sport"]
    if "wychowawc" in f:
        out += ["wychowaw"]
    return out or [f[:4]]


def fold(s):
    s = (s or "").replace("ł", "l").replace("Ł", "L")
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).lower()


def subseq(code, text):
    it = iter(text)
    return all(ch in it for ch in code)


def titlecase(s):
    s = " ".join(s.split())
    return re.sub(r"[A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźżäöüßéèáàíóú'’]+", lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower()
                  if m.group(0).islower() or m.group(0).isupper() else m.group(0), s)


def analyse(z, codes, tn, sprzeciwy=()):
    """Zwraca (decyzja, skrót, 'Imię Nazwisko', powody). decyzja: dodaj / sprawdz / odrzuc / bez_zmian."""
    imie, nazw = titlecase(z.get("imie", "")), titlecase(z.get("nazwisko", ""))
    full = f"{imie} {nazw}".strip()
    code = (z.get("skrot") or "").strip()
    why = []
    ftxt = fold(" ".join([imie, nazw, z.get("przedmioty", ""), code]))
    if any(b in re.sub(r"[^a-z]", "", ftxt) for b in BAD if len(b) > 3) or any(re.search(rf"\b{b}\b", ftxt) for b in BAD):
        return "odrzuc", code, full, ["niedozwolone lub żartobliwe słowo"]
    if not (NAME_RE.match(imie) and NAME_RE.match(nazw)) or len(imie) < 2 or len(nazw) < 2:
        return "odrzuc", code, full, ["imię lub nazwisko nie wygląda na prawdziwe"]
    if code not in codes:
        alt = [c for c in codes if c.lower() == code.lower()]
        if len(alt) == 1:
            why.append(f"poprawiono wielkość liter skrótu ({code} → {alt[0]})")
            code = alt[0]
        else:
            return "odrzuc", code, full, ["takiego skrótu nie ma w planie"]
    if code in sprzeciwy:          # nauczyciel jest na liście „bez zgody” – nie blokujemy na stałe (zgoda może się zmienić),
        # ale kierujemy do ręcznego sprawdzenia z wyraźnym ostrzeżeniem, żeby nikt nie przywrócił nazwiska przez przypadek
        return "sprawdz", code, full, why + ["UWAGA: nauczyciel na liście „bez zgody” — zatwierdzenie PRZYWRÓCI jego nazwisko"]
    fc = fold(code)
    letters = subseq(fc, fold(imie + nazw)) or subseq(fc, fold(nazw + imie))
    why.append("litery skrótu pasują do imienia i nazwiska" if letters else "litery skrótu NIE pasują do imienia i nazwiska")
    plan_subj = {s for s in codes[code] if s != "GW" and "wychowaw" not in fold(s)} or codes[code]
    given = fold(z.get("przedmioty", ""))
    if not given.strip():
        subj_ok = None
        why.append("nie podano przedmiotów")
    else:
        subj_ok = any(any(st in given for st in stems(s)) for s in plan_subj)
        why.append(("przedmioty pasują do planu" if subj_ok else "przedmioty NIE pasują do planu")
                   + f" (w planie: {', '.join(sorted(plan_subj))})")
    others = [c for c, n in tn.items() if c != code and fold(n.replace("?", "")) == fold(full)]
    if others:
        why.append(f"ta osoba ma już skrót {', '.join(others)}")
    if not letters and subj_ok is False:
        return "odrzuc", code, full, why
    known = tn.get(code)
    if known and fold(known.replace("?", "")) == fold(full):
        return "bez_zmian", code, full, why + ["to nazwisko już jest na stronie"]
    if known:
        return "sprawdz", code, full, why + [f"zmiana istniejącego nazwiska: {known} → {full}"]
    # Bez auto-publikacji: nawet mocny kandydat (litery i przedmioty pasują) trafia do ręcznego
    # zatwierdzenia w panelu – zapobiega podstawieniu wiarygodnie wyglądającego fałszywego nazwiska.
    if letters and subj_ok and not others:
        return "sprawdz", code, full, why + ["mocny kandydat – do zatwierdzenia jednym kliknięciem"]
    return "sprawdz", code, full, why


def read_lines(folder):
    f = folder / "nauczyciele.txt"
    return f.read_text(encoding="utf-8").splitlines() if f.exists() else []


def write_lines(folder, lines):
    (folder / "nauczyciele.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def set_name(lines, code, full):
    for i, ln in enumerate(lines):
        if not ln.lstrip().startswith("#") and "=" in ln and ln.split("=", 1)[0].strip() == code:
            lines[i] = f"{code} = {full}"
            return
    lines.append(f"{code} = {full}")


def remove_name(lines, code, full):
    return [ln for ln in lines if ln.lstrip().startswith("#") or "=" not in ln
            or not (ln.split("=", 1)[0].strip() == code and (not full or fold(ln.split("=", 1)[1].strip()) == fold(full)))]


def get(path, od):
    r = requests.get(API + path, params={"od": od, "szkola": "*"}, timeout=30)
    r.raise_for_status()
    return r.json()


class School:
    def __init__(self, cfg):
        self.cfg, self.id = cfg, cfg["id"]
        self.dir = ROOT / cfg["id"]
        d = self.dir / "data"
        self.sf, self.pf = d / "zgloszenia.json", d / "do-sprawdzenia.json"
        self.spf = d / "sprzeciwy.json"
        self.state = json.loads(self.sf.read_text(encoding="utf-8")) if self.sf.exists() else {"od": 0, "historia": []}
        self.state.setdefault("dec_od", 0)
        self.state.setdefault("historia", [])
        self.pending = json.loads(self.pf.read_text(encoding="utf-8")) if self.pf.exists() else []
        self.sprzeciwy = [str(c) for c in json.loads(self.spf.read_text(encoding="utf-8"))] if self.spf.exists() else []
        self.sprzeciwy_before = list(self.sprzeciwy)
        self.lines = read_lines(self.dir)
        self.before = list(self.lines)
        self.removed = []

    def plan(self):
        f = self.dir / "data" / "plan.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"cur": None, "next": None}

    def save(self):
        self.state["historia"] = self.state["historia"][-300:]
        if self.lines != self.before:
            write_lines(self.dir, self.lines)
        self.sf.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        self.pf.write_text(json.dumps(self.pending, ensure_ascii=False, indent=1), encoding="utf-8")
        if self.sprzeciwy != self.sprzeciwy_before:
            self.spf.write_text(json.dumps(sorted(set(self.sprzeciwy)), ensure_ascii=False, indent=1), encoding="utf-8")


def apply_decisions(schools):
    od = min(s.state["dec_od"] for s in schools.values())
    for d in get("/decyzje", od)["decyzje"]:
        s = schools.get(d.get("szkola", "lo13"))
        if not s or d["ts"] <= s.state["dec_od"]:
            continue
        s.state["dec_od"] = d["ts"]
        code, full, dec = d["skrot"], d.get("osoba", ""), d["decyzja"]
        if dec == "zatwierdz" and full:
            set_name(s.lines, code, full)
            if code in s.sprzeciwy:          # świadome przywrócenie: zdejmij z listy „bez zgody”
                s.sprzeciwy[:] = [c for c in s.sprzeciwy if c != code]
            what = "zatwierdzone"
        elif dec == "usun":
            s.lines[:] = remove_name(s.lines, code, full)
            what = "usunięte"
        elif dec == "sprzeciw":            # sprzeciw RODO: ukryj nazwisko i zablokuj ponowne dodanie
            if code not in s.sprzeciwy:
                s.sprzeciwy.append(code)
            s.lines[:] = remove_name(s.lines, code, "")
            what = "ukryte (sprzeciw)"
        elif dec == "sprzeciw-cofnij":
            s.sprzeciwy[:] = [c for c in s.sprzeciwy if c != code]
            what = "sprzeciw cofnięty"
        else:
            what = "odrzucone ręcznie"
        s.pending[:] = [p for p in s.pending if p["id"] != d.get("zgloszenie")]
        s.state["historia"].append({"ts": d["ts"], "skrot": code, "osoba": full, "decyzja": what})
        print(f"[{s.id}] decyzja z panelu: {what} {code} {full}")


def analyse_new(schools):
    od = min(s.state["od"] for s in schools.values())
    items = get("/zgloszenia", od)["zgloszenia"]
    n = 0
    for z in items:
        s = schools.get(z.get("szkola", "lo13"))
        if not s or z["ts"] <= s.state["od"]:
            continue
        n += 1
        plan = s.plan()
        codes = {}
        for p in (plan.get("cur"), plan.get("next")):
            if p:
                for c, subs in build.teacher_subjects(p, s.cfg.get("grupy")).items():
                    codes.setdefault(c, set()).update(subs)
        auto = {}
        for p in (plan.get("cur"), plan.get("next")):
            if p:
                auto.update(p.get("tn") or {})
        tn = {**auto, **{ln.split("=", 1)[0].strip(): ln.split("=", 1)[1].strip()
                         for ln in s.lines if "=" in ln and not ln.lstrip().startswith("#")}}
        dec, code, full, why = analyse(z, codes, tn, s.sprzeciwy)
        if dec == "dodaj":
            set_name(s.lines, code, full)
        if dec == "sprawdz":
            s.pending.append({"id": z["id"], "ts": z["ts"], "skrot": code, "osoba": full,
                              "przedmioty": z.get("przedmioty", ""), "powody": why})
        s.state["historia"].append({"ts": z["ts"], "skrot": code, "osoba": full,
                                    "decyzja": {"dodaj": "dodane automatycznie", "sprawdz": "do sprawdzenia",
                                                "odrzuc": "odrzucone automatycznie", "bez_zmian": "bez zmian"}[dec],
                                    "powody": why})
        s.state["od"] = z["ts"]
        print(f"[{s.id}] {dec:9} {code:4} {full} | {'; '.join(why)}")
    if not n:
        print("Brak nowych zgłoszeń.")


def main():
    only_decisions = "--decyzje" in sys.argv
    only_submissions = "--zgloszenia" in sys.argv
    schools = {c["id"]: School(c) for c in build.schools()}
    try:
        apply_decisions(schools)               # decyzje (w tym sprzeciwy) stosujemy w każdym uruchomieniu
        if not only_decisions:
            analyse_new(schools)
    except requests.RequestException as e:
        print(f"Nie udało się połączyć z serwerem zgłoszeń: {e}")
        return 2
    for s in schools.values():
        s.save()
    return 0


if __name__ == "__main__":
    sys.exit(main())
