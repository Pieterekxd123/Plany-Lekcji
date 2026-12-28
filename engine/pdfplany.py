"""Odczyt planów lekcji publikowanych przez szkoły jako PDF (wydruki z aSc Plan lekcji i Dobrego Planu).

PDF nie ma struktury tabeli, więc plan jest odtwarzany z położenia słów na stronie:
siatka (linie / prostokąty komórek), nagłówki dni i numery lekcji, a w komórkach – rodzaj i wielkość czcionki
(przedmiot pogrubiony, nauczyciel i sala mniejszą czcionką itd.).
Każda funkcja zwraca listę wersji planu w tym samym formacie co parsers.py.
"""
import datetime
import io
import re
import urllib.parse as up
from collections import Counter, defaultdict

import pdfplumber

from parsers import get, hours_norm, pack, pl_date, session

DAYS = {"pn": 0, "pon": 0, "poniedziałek": 0, "wt": 1, "wtorek": 1, "śr": 2, "środa": 2, "czw": 3, "cz": 3,
        "czwartek": 3, "pi": 4, "pt": 4, "pią": 4, "piątek": 4}
TIME_RE = re.compile(r"^\d{1,2}[:.]\d{2}$")
GROUP_RE = re.compile(r"^\d[A-Za-z]{1,2}\d?(/\d?[A-Za-z]{1,2}\d?)*$")   # 1A, 1A/1B/1C
ROOM_RE = re.compile(r"^(\d\.\d{2}[a-z]?|SW-?\d+|[A-Z]?\d{1,3}[a-z]?)$")


def load_pdf(s, url):
    r = get(s, url)
    r.raise_for_status()
    if not r.content.startswith(b"%PDF"):
        raise RuntimeError(f"to nie jest plik PDF: {url}")
    return pdfplumber.open(io.BytesIO(r.content))


def words(page):
    return page.extract_words(extra_attrs=["fontname", "size"], keep_blank_chars=False, use_text_flow=False)


def cx(o):
    return (o["x0"] + o["x1"]) / 2


def cy(o):
    return (o["top"] + o["bottom"]) / 2


def bold(w):
    return "bold" in w["fontname"].lower()


def cluster(vals, tol=2.0):
    out = []
    for v in sorted(vals):
        if not out or v - out[-1][-1] > tol:
            out.append([v])
        else:
            out[-1].append(v)
    return [sum(c) / len(c) for c in out]


def lines_of(ws, tol=3.0):
    """Grupuje słowa w wiersze tekstu (po położeniu w pionie), każdy wiersz od lewej."""
    rows = []
    for w in sorted(ws, key=lambda w: (w["top"], w["x0"])):
        for r in rows:
            if abs(r[0]["top"] - w["top"]) <= tol:
                r.append(w)
                break
        else:
            rows.append([w])
    return [sorted(r, key=lambda w: w["x0"]) for r in sorted(rows, key=lambda r: r[0]["top"])]


def period_times(ws, xmax):
    """Numery lekcji i godziny z lewej kolumny: [(numer, y_środka, 'G:MM–G:MM')]."""
    nums = [w for w in ws if w["x1"] <= xmax and re.fullmatch(r"\d{1,2}\.?", w["text"]) and w["size"] >= 7]
    times = [w for w in ws if w["x1"] <= xmax + 5 and TIME_RE.match(w["text"])]
    out = []
    for n in nums:
        below = sorted([t for t in times if 0 < t["top"] - n["top"] < 30 and abs(cx(t) - cx(n)) < 40], key=lambda t: (t["top"], t["x0"]))
        hr = hours_norm(f"{below[0]['text']}-{below[1]['text']}") if len(below) >= 2 else ""
        out.append((n["text"].rstrip("."), cy(n), hr))
    return out


def merge_periods(pages_periods):
    """Ujednolica listy lekcji z wielu stron → (numery, godziny)."""
    hrs = {}
    for per in pages_periods:
        for num, _, hr in per:
            if hr and num not in hrs:
                hrs[num] = hr
    nums = sorted(hrs, key=lambda n: int(n))
    return nums, [hrs[n] for n in nums]


def date_from(text):
    m = re.search(r"(\d{1,2})[._-](\d{1,2})[._-](\d{4})", text or "")
    if m:
        return datetime.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    m = re.search(r"(\d{4})[._-](\d{1,2})[._-](\d{1,2})", text or "")
    if m:
        return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


def finish(classes, per_class, periods_all, frm, tn=None):
    nums, hrs = merge_periods(periods_all)
    idx = {n: i for i, n in enumerate(nums)}
    lessons = []
    for ci, les in enumerate(per_class):
        for d, num, subj, n, room, grp in les:
            if num in idx and 0 <= d <= 4 and subj:
                lessons.append((ci, d, idx[num], subj, n, room, "", grp))
    if len(classes) < 3 or len(lessons) < 50:
        raise RuntimeError(f"odczytano za mało danych z PDF ({len(classes)} klas, {len(lessons)} lekcji)")
    return [pack(classes, hrs, nums, lessons, pl_date(frm) if frm else "—", frm.isoformat() if frm else "", tn)]


# ---------------------------------------------------------------- Dobry Plan – wydruk PDF (LO I)
def dobryplan_pdf(cfg):
    s = session()
    r = get(s, cfg["zrodlo"])
    r.raise_for_status()
    links = re.findall(r'<a[^>]*href="([^"]+\.pdf)"[^>]*?(?:title="([^"]*)")?[^>]*>', r.text)
    pick = [(u, t) for u, t in links if re.search(cfg.get("wzor", r"oddzia"), (u + " " + t), re.I)]
    if not pick:
        raise RuntimeError("na stronie szkoły nie ma pliku z planem oddziałów")
    url, title = pick[0]
    pdf = load_pdf(s, up.urljoin(cfg["zrodlo"], url))
    classes, per_class, periods_all, frm = [], [], [], date_from(title)
    for page in pdf.pages:
        ws = words(page)
        if not ws:
            continue
        head = [w for w in ws if w["text"].lower() in DAYS and bold(w)]
        if len(head) < 5:
            continue
        name = min((w for w in ws if w["top"] < min(h["top"] for h in head) and w["size"] >= 11), key=lambda w: w["top"], default=None)
        if not name:
            continue
        if not frm:
            m = re.search(r"obowiązuje od:?\s*(\d{1,2}\.\d{1,2}\.\d{4})", page.extract_text() or "", re.I)
            frm = date_from(m.group(1)) if m else None
        thin_h = [r for r in page.rects if r["height"] < 2 and r["width"] > 20]
        thin_v = [r for r in page.rects if r["width"] < 2 and r["height"] > 10]
        ys = cluster([r["top"] for r in thin_h])
        xs = cluster([r["x0"] for r in thin_v])
        head_bottom = max(h["bottom"] for h in head)
        ys = [y for y in ys if y >= head_bottom - 1]
        day_cols = []
        for h in sorted(head, key=cx):
            left = max([x for x in xs if x < cx(h)], default=None)
            right = min([x for x in xs if x > cx(h)], default=None)
            if left is not None and right is not None:
                day_cols.append((DAYS[h["text"].lower()], left, right))
        if len(day_cols) < 5 or len(ys) < 3:
            continue
        left_edge = min(c[1] for c in day_cols)
        per = period_times(ws, left_edge)
        periods_all.append(per)
        les = []
        for top, bot in zip(ys, ys[1:]):
            nums = [p for p in per if top <= p[1] <= bot]
            if not nums:
                continue
            num = nums[0][0]
            for d, l, rgt in day_cols:
                cell = [w for w in ws if l < cx(w) < rgt and top < cy(w) < bot]
                for line in lines_of(cell):
                    k = 0
                    while k < len(line) and bold(line[k]):
                        k += 1
                    if k == 0:
                        continue
                    subj = " ".join(w["text"] for w in line[:k])
                    rest = " ".join(w["text"] for w in line[k:])
                    grp = ""
                    m = re.search(r"\(gr\.\s*([^)]*)\)\s*$", rest)
                    if m:
                        grp, rest = m.group(1).strip(), rest[:m.start()].strip()
                    tk = rest.split()
                    teacher = tk[0] if tk else ""
                    room = " ".join(tk[1:])
                    les.append((d, num, subj, teacher, room, grp))
        classes.append(name["text"])
        per_class.append(les)
    return finish(classes, per_class, periods_all, frm)


# ---------------------------------------------------------------- aSc – wydruk PDF, dni w kolumnach (LO X)
def _asc_grid_page(page):
    """Zwraca (tytuł, okresy, komórki[(dzień, [numery], słowa)]) dla strony aSc z dniami w kolumnach."""
    ws = words(page)
    if not ws:
        return None
    title_w = [w for w in ws if w["size"] >= 18 and w["top"] < 70 and w["text"].lower() not in DAYS]
    head = [w for w in ws if w["text"].lower() in DAYS and w["size"] >= 12 and w["top"] < 130]
    if len(head) < 5:
        return None
    days = sorted(((DAYS[h["text"].lower()], cx(h)) for h in head), key=lambda t: t[1])
    left_edge = days[0][1] - (days[1][1] - days[0][1]) / 2
    per = period_times(ws, left_edge)
    head_bottom = max(h["bottom"] for h in head)
    rects = [r for r in page.rects if r["width"] < page.width * 0.6 and r["height"] < page.height * 0.4
             and r["x0"] >= left_edge - 3 and r["top"] >= head_bottom]
    owner = defaultdict(list)
    for w in ws:
        if w["top"] < head_bottom or cx(w) < left_edge:
            continue
        inside = [r for r in rects if r["x0"] <= cx(w) <= r["x1"] and r["top"] <= cy(w) <= r["bottom"]]
        if inside:
            r = min(inside, key=lambda r: r["width"] * r["height"])
            owner[id(r)].append(w)
    cells = []
    for r in rects:
        if id(r) not in owner:
            continue
        d = min(days, key=lambda t: abs(t[1] - cx(r)))[0]
        nums = [p[0] for p in per if r["top"] - 1 <= p[1] <= r["bottom"] + 1]
        if nums:
            cells.append((d, nums, owner[id(r)]))
    title = " ".join(w["text"] for w in sorted(title_w, key=lambda w: w["x0"]))
    return title, per, cells


def asc_pdf(cfg):
    s = session()
    r = get(s, cfg["zrodlo"])
    r.raise_for_status()
    pdfs = re.findall(r'href="([^"]+\.pdf)"', r.text)
    kl = [u for u in pdfs if re.search(cfg.get("wzor", "klas"), u, re.I)]
    na = [u for u in pdfs if re.search(cfg.get("wzor_n", "nauczyc"), u, re.I)]
    if not kl:
        raise RuntimeError("na stronie szkoły nie ma pliku z planem klas")
    url = up.urljoin(cfg["zrodlo"], kl[0])
    frm = date_from(url.rsplit("/", 1)[-1])
    pdf = load_pdf(s, url)
    pages = [p for p in (_asc_grid_page(pg) for pg in pdf.pages) if p]
    # czcionka nauczyciela: mniejsza z dwóch niepogrubionych w komórce
    tsz = Counter()
    for _, _, cells in pages:
        for _, _, ws in cells:
            nb = [w for w in ws if not bold(w)]
            if len(nb) == 2 and round(nb[0]["size"], 1) != round(nb[1]["size"], 1):
                tsz[round(min(w["size"] for w in nb), 1)] += 1
    t_size = tsz.most_common(1)[0][0] if tsz else None
    classes, per_class, periods_all = [], [], []
    by_code = defaultdict(set)   # skrót → {(dzień, numer, sala)}
    for title, per, cells in pages:
        les = []
        for d, nums, ws in cells:
            subj = " ".join(w["text"] for w in ws if bold(w))
            nb = [w for w in ws if not bold(w)]
            if not subj or not nb:
                continue
            if t_size is not None:
                tw = [w for w in nb if abs(w["size"] - t_size) < 0.3]
            else:
                tw = [min(nb, key=lambda w: (w["top"] < cy(w), w["x0"]))]
            teacher = tw[0]["text"] if tw else ""
            room = " ".join(w["text"] for w in nb if w not in tw[:1])
            for num in nums:
                les.append((d, num, subj, teacher, room, ""))
                if teacher:
                    by_code[teacher].add((d, num, room))
        classes.append(title)
        per_class.append(les)
        periods_all.append(per)
    tn = {}
    if na:
        try:
            tn = _asc_teacher_names(load_pdf(s, up.urljoin(cfg["zrodlo"], na[0])), by_code)
        except Exception as e:  # nazwiska są dodatkiem – plan działa i bez nich
            print(f"[{cfg['id']}] nie udało się odczytać nazwisk z planu nauczycieli: {e}")
    return finish(classes, per_class, periods_all, frm, tn)


def _fold(t):
    import unicodedata
    t = t.replace("ł", "l").replace("Ł", "L")
    return "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c)).lower()


def _letters_ok(code, parts):
    """Litery skrótu występują po kolei w „nazwisko+imię” albo „imię+nazwisko”."""
    c = re.sub(r"[^a-z]", "", _fold(code))
    for txt in ("".join(parts), "".join(parts[1:] + parts[:1])):
        it = iter(_fold(txt))
        if c and all(ch in it for ch in c):
            return True
    return False


def _asc_teacher_names(pdf, by_code):
    """Dopasowuje strony planu nauczycieli (tytuł = nazwisko i imię) do skrótów z planów klas."""
    tn, used = {}, set()
    for pg in pdf.pages:
        p = _asc_grid_page(pg)
        if not p or not p[0]:
            continue
        title, _, cells = p
        slots = set()
        for d, nums, ws in cells:
            toks = {w["text"] for w in ws}
            for n in nums:
                slots.add((d, n, frozenset(toks)))
        if not slots:
            continue
        best, score = None, 0
        for code, have in by_code.items():
            sc = sum(1 for d, n, toks in slots if any((d, n, room) in have for room in toks)
                     or ((d, n, "") in have))
            if sc > score:
                best, score = code, sc
        parts = title.split()
        if best and best not in used and score >= max(2, 0.6 * len(slots)) and _letters_ok(best, parts):
            name = " ".join(parts[1:] + parts[:1]) if len(parts) >= 2 else title   # „Nazwisko Imię” → „Imię Nazwisko”
            tn[best] = name
            used.add(best)
    return tn


# ---------------------------------------------------------------- aSc – kolorowy wydruk, dni w wierszach, PDF na klasę (ALO PWr)
def asc_rows_pdf(cfg):
    s = session()
    r = get(s, cfg["zrodlo"])
    r.raise_for_status()
    links = list(dict.fromkeys(re.findall(r'href="([^"]+\.pdf)"', r.text)))
    links = [u for u in links if re.search(cfg.get("wzor", r"klas"), u, re.I)]
    if not links:
        raise RuntimeError("na stronie szkoły nie ma planów klas w PDF")
    frm = None
    for u in links:
        m = re.search(r"/(\d{4})/\d{2}/(\d{1,2})\.(\d{1,2})", u)
        if m:
            d = datetime.date(int(m.group(1)), int(m.group(3)), int(m.group(2)))
            frm = max(frm, d) if frm else d
    classes, per_class, periods_all = [], [], []
    for u in links:
        pdf = load_pdf(s, up.urljoin(cfg["zrodlo"], u))
        for page in pdf.pages:
            res = _asc_rows_page(page)
            if res:
                classes.append(res[0])
                per_class.append(res[2])
                periods_all.append(res[1])
    return finish(classes, per_class, periods_all, frm)


def _asc_rows_page(page):
    ws = words(page)
    title = min((w for w in ws if w["size"] >= 18 and w["top"] < 60), key=lambda w: w["top"], default=None)
    dayw = [w for w in ws if w["text"].lower() in DAYS and w["size"] >= 14]
    if not title or len(dayw) < 5:
        return None
    days = sorted(((DAYS[w["text"].lower()], cy(w)) for w in dayw), key=lambda t: t[1])
    grid_top = days[0][1] - (days[1][1] - days[0][1]) / 2
    grid_left = max(w["x1"] for w in dayw) + 2
    nums = [w for w in ws if w["bottom"] <= grid_top and re.fullmatch(r"\d{1,2}\.?", w["text"]) and w["top"] > title["bottom"]]
    times = [w for w in ws if w["bottom"] <= grid_top + 2 and TIME_RE.match(w["text"])]
    per = []
    for n in nums:
        near = sorted([t for t in times if 0 < t["top"] - n["top"] < 25 and abs(cx(t) - cx(n)) < 30], key=lambda t: t["x0"])
        hr = hours_norm(f"{near[0]['text']}-{near[1]['text']}") if len(near) >= 2 else ""
        per.append((n["text"].rstrip("."), cx(n), hr))
    rects = [r for r in page.rects if r["top"] >= grid_top - 2 and r["x0"] >= grid_left - 2
             and r["width"] < page.width * 0.5 and r["height"] < page.height * 0.3]
    owner = defaultdict(list)
    for w in ws:
        if cy(w) < grid_top or cx(w) < grid_left:
            continue
        inside = [r for r in rects if r["x0"] <= cx(w) <= r["x1"] and r["top"] <= cy(w) <= r["bottom"]]
        if inside:
            owner[id(min(inside, key=lambda r: r["width"] * r["height"]))].append(w)
    les = []
    cname = title["text"]
    for r in rects:
        cell = owner.get(id(r))
        if not cell:
            continue
        teacher = [w for w in cell if "times" in w["fontname"].lower()]
        rest = [w for w in cell if w not in teacher]
        if not rest:
            continue
        small = min(w["size"] for w in rest)
        subj_t = [w["text"] for w in rest if w["size"] < small + 0.3]
        others = [w["text"] for w in sorted([w for w in rest if w["size"] >= small + 0.3], key=lambda w: (-w["size"], w["x0"]))]
        # w małych komórkach wszystko ma tę samą czcionkę – rozdzielamy po wyglądzie słów
        toks = subj_t + others
        grp_t = [t for t in toks if GROUP_RE.match(t)]
        room_t = [t for t in toks if ROOM_RE.match(t) and t not in grp_t]
        subj = " ".join(t for t in subj_t if t not in grp_t and t not in room_t and not re.search(r"\d.*/|/.*\d", t))
        if not subj:
            continue
        room = room_t[0] if room_t else next((t for t in others if t not in grp_t), "")
        grp = " ".join(t for t in grp_t if t != cname)
        d = min(days, key=lambda t: abs(t[1] - cy(r)))[0]
        for num, x, _ in per:
            if r["x0"] - 1 <= x <= r["x1"] + 1:
                les.append((d, num, subj, teacher[0]["text"] if teacher else "", room, grp))
    return cname, [(n, 0, h) for n, _, h in per], les


# ---------------------------------------------------------------- aSc – wydruk bez pogrubień („Microsoft Print to PDF”, LO II)
TEACHER_RE = re.compile(r"^[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż]+[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż]*$")


def _asc_plain_page(page):
    """Komórki rozpoznawane po słowie przedmiotu (największa czcionka). Pod nim: sala z lewej, nauczyciel z prawej;
    nad nim: grupa."""
    ws = words(page)
    title = max((w for w in ws if w["top"] < 50), key=lambda w: w["size"], default=None)
    head = [w for w in ws if w["text"].lower() in DAYS and w["size"] >= 12 and w["top"] < 130]
    if not title or len(head) < 5:
        return None
    days = sorted(((DAYS[h["text"].lower()], cx(h)) for h in head), key=lambda t: t[1])
    step = days[1][1] - days[0][1]
    left_edge = days[0][1] - step / 2
    head_bottom = max(h["bottom"] for h in head)
    per = period_times(ws, left_edge)
    body = [w for w in ws if w["top"] > head_bottom and cx(w) > left_edge and w["top"] < page.height - 40]
    big = max((w["size"] for w in body), default=0)
    subj = [w for w in body if w["size"] >= big * 0.85]
    rest = [w for w in body if w["size"] < big * 0.85]
    vl = [l for l in page.lines if abs(l["x0"] - l["x1"]) < 1]
    hl = [l for l in page.lines if abs(l["top"] - l["bottom"]) < 1]
    groups = defaultdict(list)

    def box(w):
        x, y = cx(w), cy(w)
        lft = max([l["x0"] for l in vl if l["x0"] < x and l["top"] - 1 <= y <= l["bottom"] + 1], default=None)
        rgt = min([l["x0"] for l in vl if l["x0"] > x and l["top"] - 1 <= y <= l["bottom"] + 1], default=None)
        top = max([l["top"] for l in hl if l["top"] < y and l["x0"] - 1 <= x <= l["x1"] + 1], default=None)
        bot = min([l["top"] for l in hl if l["top"] > y and l["x0"] - 1 <= x <= l["x1"] + 1], default=None)
        return None if None in (lft, rgt, top, bot) else (lft, rgt, top, bot)
    boxes = {id(sw): box(sw) for sw in subj}
    for w in rest:
        for sw in subj:
            b = boxes[id(sw)]
            if b and b[0] < cx(w) < b[1] and b[2] < cy(w) < b[3]:
                groups[id(sw)].append(w)
                break
    les = []
    for s in subj:
        g = groups.get(id(s), [])
        above = [w for w in g if w["bottom"] <= s["top"] + 1]
        below = sorted([w for w in g if w not in above], key=lambda w: w["x0"])
        teacher = room = ""
        if len(below) >= 2:
            room, teacher = below[0]["text"], below[-1]["text"]
        elif below:
            if TEACHER_RE.match(below[0]["text"]):
                teacher = below[0]["text"]
            else:
                room = below[0]["text"]
        d = min(days, key=lambda t: abs(t[1] - cx(s)))[0]
        if not per:
            continue
        num = min(per, key=lambda p: abs(p[1] - cy(s)))[0]
        les.append((d, num, s["text"], teacher, room, " ".join(w["text"] for w in above)))
    return title["text"], per, les


def asc_plain_pdf(cfg):
    s = session()
    r = get(s, cfg["zrodlo"])
    r.raise_for_status()
    arts = re.findall(r'href="((?:https?://[^"]*)?art,[^"]+)"', r.text)
    if not arts:
        raise RuntimeError("na stronie szkoły nie ma artykułu z planem")
    art = up.urljoin(cfg["zrodlo"], arts[0])
    ra = get(s, art)
    ra.raise_for_status()
    files = re.findall(r'href="([^"]*getfile[^"]*)"', ra.text)
    if not files:
        raise RuntimeError("w artykule z planem nie ma załącznika")
    from parsers import parse_pl_date
    title = re.search(r"<title>([^<]*)", ra.text)
    frm = parse_pl_date(title.group(1) if title else "") or parse_pl_date(art.replace("-", " ")) or date_from(ra.text[:5000])
    pdf = load_pdf(s, up.urljoin(art, files[0].replace("&amp;", "&")))
    classes, per_class, periods_all = [], [], []
    for page in pdf.pages:
        res = _asc_plain_page(page)
        if res and res[2]:
            classes.append(res[0])
            per_class.append(res[2])
            periods_all.append(res[1])
    return finish(classes, per_class, periods_all, frm)


PDF_PARSERS = {"dobryplan_pdf": dobryplan_pdf, "asc_pdf": asc_pdf, "asc_rows_pdf": asc_rows_pdf, "asc_plain_pdf": asc_plain_pdf}
