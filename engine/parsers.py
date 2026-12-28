"""Odczyt publicznych planów lekcji w różnych formatach.

Każdy parser zwraca listę wersji planu (zwykle jedną). Wersja to słownik:
  valid – tekst „obowiązuje od” do pokazania („—”, gdy szkoła nie podaje),
  from  – data ISO początku obowiązywania albo "",
  subj  – lista przedmiotów, cl – lista klas, hrs – godziny „8:00–8:45”, hn – numery lekcji,
  raw   – lekcje „klasa|dzień+lekcja|przedmiot|nauczyciel|sala|grupa_międzyoddz|grupa” złączone „;”,
  tn    – nazwiska nauczycieli podane przez szkołę {skrót: "Imię Nazwisko"}.
"""
import datetime
import json
import re
import time

import requests
from bs4 import BeautifulSoup

# serwery GitHub Actions nie mają IPv6 – łączymy się tylko po IPv4 (inaczej np. EduPage zwraca „Network is unreachable”)
import socket  # noqa: E402
import urllib3.util.connection as _uc  # noqa: E402
_uc.allowed_gai_family = lambda: socket.AF_INET

UA = "Plany-Lekcji (nieoficjalne zestawienie planow lekcji)"
MONTHS = ["stycznia", "lutego", "marca", "kwietnia", "maja", "czerwca", "lipca",
          "sierpnia", "września", "października", "listopada", "grudnia"]
CLASS_RE = re.compile(r"^[1-4]\s?[A-Za-z]{1,3}\d?$")


def session():
    s = requests.Session()
    s.headers["User-Agent"] = UA
    return s


def get(s, url, **kw):
    for attempt in range(4):
        try:
            r = s.get(url, timeout=40, **kw)
            if r.status_code >= 500:
                raise requests.RequestException(f"HTTP {r.status_code}")
            return r
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(10 * (attempt + 1))


def pl_date(d):
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def parse_pl_date(s):
    m = re.search(r"(\d{1,2})\s+([a-ząćęłńóśźż]+)\s+(\d{4})", s or "", re.I)
    if not m or m.group(2).lower() not in MONTHS:
        return None
    return datetime.date(int(m.group(3)), MONTHS.index(m.group(2).lower()) + 1, int(m.group(1)))


def hours_norm(t):
    t = re.sub(r"\s+", "", t.replace("\u2013", "-").replace("\u2014", "-"))
    m = re.match(r"(\d{1,2}[:.]\d{2})-(\d{1,2}[:.]\d{2})", t)
    return f"{m.group(1).replace('.', ':')}–{m.group(2).replace('.', ':')}" if m else t


def pack(classes, hrs, hn, lessons, valid="—", frm="", tn=None):
    """lessons: krotki (klasa_idx, dzień, lekcja_idx, przedmiot, nauczyciel, sala, grupa_mo, grupa)."""
    subj, seen, out = [], {}, []
    for l in lessons:
        ci, d, h, s, n, r, g, q = l
        s = " ".join(str(s).split())
        if s not in seen:
            seen[s] = len(subj)
            subj.append(s)
        row = "|".join([str(ci), f"{d}{h}", str(seen[s]), clean(n), clean(r), clean(g), clean(q)])
        if row not in out:
            out.append(row)
    return {"valid": valid, "from": frm, "subj": subj, "cl": classes, "hrs": hrs, "hn": hn,
            "raw": ";".join(out), "tn": tn or {}}


def clean(x):
    return " ".join(str(x or "").replace("|", "/").replace(";", ",").split())


# ---------------------------------------------------------------- Vulcan Optivum (LO XIII)
def optivum(cfg):
    base = cfg["zrodlo"]
    s = session()
    classes, grids, hours, valid = [], [], [], ""
    for i in range(1, 81):
        r = get(s, base.format(i))
        if r.status_code == 404:
            continue
        r.raise_for_status()
        r.encoding = "utf-8"
        html = r.text
        soup = BeautifulSoup(html, "html.parser")
        name = soup.select_one(".tytulnapis").get_text(strip=True)
        rows = soup.select("table.tabela tr")[1:]
        hrs, grid = [], []
        for tr in rows:
            tds = tr.find_all("td", recursive=False)
            hrs.append(tds[1].get_text().strip())
            days = []
            for td in tds[2:]:
                segs = []
                for frag in re.split(r"<br\s*/?>", td.decode_contents(), flags=re.I):
                    f = BeautifulSoup(frag, "html.parser")
                    txt = f.get_text().replace("\xa0", " ").strip()
                    if txt:
                        segs.append((txt, f.select_one(".n") is not None))
                days.append(segs)
            grid.append(days)
        m = re.search(r"Obowiązuje od:\s*([^<\r\n]+)", html)
        valid = valid or (m.group(1).strip() if m else "")
        classes.append(name)
        grids.append(grid)
        if len(hrs) > len(hours):
            hours = hrs
    if len(classes) < 5:
        raise RuntimeError(f"znaleziono tylko {len(classes)} klas")
    lessons = []
    for ci, grid in enumerate(grids):
        for h, row in enumerate(grid):
            for d, segs in enumerate(row):
                for txt, has_n in segs:
                    tk = txt.split()
                    room = tk.pop()
                    n = g = ""
                    if has_n:
                        n = tk.pop()
                    else:
                        g = tk.pop()
                    lessons.append((ci, d, h, " ".join(tk), n, room, g, ""))
    d = parse_pl_date(valid)
    return [pack(classes, [hours_norm(h) for h in hours], [str(i + 1) for i in range(len(hours))], lessons,
                 valid or "—", d.isoformat() if d else "")]


# ---------------------------------------------------------------- Zorza (LO III)
def zorza(cfg):
    base = cfg["zrodlo"].rstrip("/")
    s = session()
    r = get(s, base + "/timetable/")
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    opts = [(o["value"], o.get_text(strip=True)) for o in soup.select('select[name="class"] option[value]') if o["value"]]
    if len(opts) < 5:
        raise RuntimeError(f"znaleziono tylko {len(opts)} klas")
    classes, lessons, tn, hrs, hn = [], [], {}, {}, {}
    for cid, cname in opts:
        r = get(s, f"{base}/timetable/class/{cid}/")
        r.raise_for_status()
        p = BeautifulSoup(r.text, "html.parser")
        ci = len(classes)
        classes.append(cname)
        for tr in p.select("table.timetable tbody tr"):
            tds = tr.find_all("td", recursive=False)
            if len(tds) < 7:
                continue
            num = tds[0].get_text(strip=True)
            if not num.lstrip("-").isdigit():
                continue
            num = int(num)
            hrs[num] = hours_norm(tds[1].get_text(" ", strip=True))
            for d, td in enumerate(tds[2:7]):
                for les in td.select(".lesson-onerow, .lesson"):
                    t = les.select_one(".teacher")
                    sj = les.select_one(".subject")
                    rm = les.select_one(".room")
                    code = t.get_text(strip=True) if t else ""
                    if t and t.get("title") and code:
                        tn[code] = " ".join(t["title"].split())
                    subj = (sj.get("title") or sj.get_text(" ", strip=True)) if sj else "?"
                    grp = les.select_one(".group")
                    lessons.append((ci, d, num, subj, code, rm.get_text(strip=True) if rm else "", "",
                                    grp.get_text(" ", strip=True) if grp else ""))
    nums = sorted(hrs)
    idx = {n: i for i, n in enumerate(nums)}
    lessons = [(c, d, idx[h], *rest) for c, d, h, *rest in lessons]
    return [pack(classes, [hrs[n] for n in nums], [str(n) for n in nums], lessons, tn=tn)]


# ---------------------------------------------------------------- Dobry Plan (LO VII)
def _expand(table):
    """Rozwija tabelę z rowspan/colspan do macierzy odwołań do komórek <td>."""
    grid = {}
    rows = table.select("tbody > tr") or table.find_all("tr")
    for r, tr in enumerate(rows):
        c = 0
        for td in tr.find_all(["td", "th"], recursive=False):
            while (r, c) in grid:
                c += 1
            rs, cs = int(td.get("rowspan", 1) or 1), int(td.get("colspan", 1) or 1)
            for dr in range(rs):
                for dc in range(cs):
                    grid[(r + dr, c + dc)] = td
            c += cs
    nr = max((k[0] for k in grid), default=-1) + 1
    nc = max((k[1] for k in grid), default=-1) + 1
    return [[grid.get((r, c)) for c in range(nc)] for r in range(nr)]


def dobryplan(cfg):
    s = session()
    cache = cfg["_dir"] / "data" / "zrodlo.txt" if cfg.get("_dir") else None
    if cfg.get("plan"):          # stały adres planu (np. LO XV)
        links, url = [], cfg["plan"]
    else:
        r = get(s, cfg["zrodlo"])
        r.raise_for_status()
        links = re.findall(r'href=["\']([^"\']*/Plany/[^"\']+)["\']', r.text, re.I)
    if cfg.get("plan"):
        pass
    elif links:
        url = requests.compat.urljoin(cfg["zrodlo"], links[0])
        if cache:
            cache.write_text(url, encoding="utf-8")
    elif cache and cache.exists():   # strona szkoły czasem nie pokazuje linku – ostatni znany adres planu
        url = cache.read_text(encoding="utf-8").strip()
    else:
        raise RuntimeError("na stronie szkoły nie ma linku do planu")
    m = re.search(r"(\d{2})-(\d{2})-(\d{4})", url)
    frm = datetime.date(int(m.group(3)), int(m.group(2)), int(m.group(1))) if m else None
    r = get(s, url)
    r.raise_for_status()
    r.encoding = "utf-8"
    soup = BeautifulSoup(r.text, "html.parser")
    section, sec_of = None, {}
    for el in soup.select("nav .h, nav a"):
        if "h" in (el.get("class") or []):
            section = el.get_text(strip=True).lower()
        elif el.get("href", "").startswith("#") and section:
            sec_of[el["href"][1:]] = section
    tn = {}
    for t in soup.select("table.plan"):
        if sec_of.get(t.get("id"), "").startswith("nauczyc"):
            cap = t.find("caption")
            mm = re.match(r"(.+?)\s*\(([^)]+)\)\s*$", cap.get_text(" ", strip=True) if cap else "")
            if mm:
                tn[mm.group(2).strip()] = mm.group(1).strip()
    classes, lessons, hrs, hn = [], [], {}, {}
    for t in soup.select("table.plan"):
        if not sec_of.get(t.get("id"), "").startswith("oddzia"):
            continue
        cap = t.find("caption")
        ci = len(classes)
        classes.append(cap.get_text(strip=True) if cap else t["id"])
        M = _expand(t)
        seen = set()
        for row in M:
            if len(row) < 17 or row[0] is None:
                continue
            num = row[0].get_text(strip=True)
            if not num.isdigit():
                continue
            num = int(num)
            hrs[num] = hours_norm(row[1].get_text(" ", strip=True))
            for d in range(5):
                a, b, c = row[2 + 3 * d: 5 + 3 * d]
                if a is None or id(a) in seen:
                    continue
                seen.add(id(a))
                subj = a.get_text(" ", strip=True)
                if not subj or a is b:
                    continue
                n = b.get_text(" ", strip=True) if b is not None and b is not a else ""
                rm = c.get_text(" ", strip=True) if c is not None and c is not b else ""
                lessons.append((ci, d, num, subj, n, rm, "", ""))
    if len(classes) < 5:
        raise RuntimeError(f"znaleziono tylko {len(classes)} klas")
    nums = sorted(hrs)
    idx = {n: i for i, n in enumerate(nums)}
    lessons = [(c, d, idx[h], *rest) for c, d, h, *rest in lessons]
    return [pack(classes, [hrs[n] for n in nums], [str(n) for n in nums], lessons,
                 pl_date(frm) if frm else "—", frm.isoformat() if frm else "", tn)]


# ---------------------------------------------------------------- EduPage (LO VIII)
def _edu(s, base, func, args):
    r = s.post(f"{base}/timetable/server/{func}",
               data=json.dumps({"__args": args, "__gsh": "00000000"}),
               headers={"Content-Type": "application/json; charset=utf-8"}, timeout=40)
    r.raise_for_status()
    return r.json()["r"]


def edupage(cfg):
    base = cfg["zrodlo"].rstrip("/")
    s = session()
    get(s, base + "/timetable/")  # ciasteczko sesji
    today = datetime.date.today()
    year = today.year if today.month >= 8 else today.year - 1
    tts = []
    for y in (year, year + 1):
        try:
            tts += _edu(s, base, "ttviewer.js?__func=getTTViewerData", [None, y])["regular"]["timetables"]
        except Exception:
            pass
    tts = [t for t in tts if not t.get("hidden") and t.get("datefrom")]
    if not tts:
        raise RuntimeError("EduPage nie podaje żadnego planu")
    tts.sort(key=lambda t: t["datefrom"])
    past = [t for t in tts if t["datefrom"] <= today.isoformat()]
    future = [t for t in tts if t["datefrom"] > today.isoformat()]
    pick = ([past[-1]] if past else []) + future[:1]
    return [_edu_plan(s, base, t) for t in pick]


def _edu_plan(s, base, tt):
    data = _edu(s, base, "regulartt.js?__func=regularttGetData", [None, str(tt["tt_num"])])
    T = {t["id"]: {r["id"]: r for r in t.get("data_rows", [])} for t in data["dbiAccessorRes"]["tables"]}
    cls_rows = [c for c in T["classes"].values() if CLASS_RE.match(c.get("short") or c.get("name") or "")]
    cls_rows.sort(key=lambda c: (c.get("short") or c["name"]).lower())
    cidx = {c["id"]: i for i, c in enumerate(cls_rows)}
    classes = [c.get("short") or c["name"] for c in cls_rows]
    periods = sorted(T["periods"].values(), key=lambda p: int(p["period"]))
    pidx = {str(p["period"]): i for i, p in enumerate(periods)}
    hrs = [f"{int(p['starttime'][:2])}:{p['starttime'][3:5]}–{int(p['endtime'][:2])}:{p['endtime'][3:5]}" for p in periods]
    hn = [str(p.get("short") or p["period"]) for p in periods]
    lessons = []
    for card in T["cards"].values():
        les = T["lessons"].get(card.get("lessonid"))
        if not les or not card.get("period") or str(card["period"]) not in pidx:
            continue
        days = card.get("days") or ""
        if "1" not in days:
            continue
        d = days.index("1")
        if d > 4:
            continue
        subj = (T["subjects"].get(les.get("subjectid")) or {}).get("name") or "?"
        teachers = [(T["teachers"].get(t) or {}).get("short", "") for t in les.get("teacherids", [])] or [""]
        rooms = [(T["classrooms"].get(r) or {}).get("short", "") for r in card.get("classroomids", [])] or [""]
        groups = {}
        for g in les.get("groupids", []):
            gr = T["groups"].get(g)
            if gr and not gr.get("entireclass"):
                groups[gr.get("classid")] = gr.get("name", "")
        start = pidx[str(card["period"])]
        for h in range(start, min(start + int(les.get("durationperiods") or 1), len(periods))):
            for c in les.get("classids", []):
                if c not in cidx:
                    continue
                for i, t in enumerate(teachers):
                    rm = rooms[i] if i < len(rooms) else rooms[-1]
                    lessons.append((cidx[c], d, h, subj, t, rm, "", groups.get(c, "")))
    frm = datetime.date.fromisoformat(tt["datefrom"])
    return pack(classes, hrs, hn, lessons, pl_date(frm), frm.isoformat())


PARSERS = {"optivum": optivum, "zorza": zorza, "dobryplan": dobryplan, "edupage": edupage}


def parser(fmt):
    if fmt not in PARSERS:
        import pdfplany  # odczyt PDF (wymaga pdfplumber) – ładowany tylko, gdy potrzebny
        PARSERS.update(pdfplany.PDF_PARSERS)
    return PARSERS[fmt]
