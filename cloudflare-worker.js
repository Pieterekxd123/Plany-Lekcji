// Plany lekcji (wrocławskie licea) – zgłoszenia nazwisk nauczycieli + panel zatwierdzania z kontami.
// Jeden Worker dla wszystkich szkół (repo Plany-Lekcji) i dla starej strony LO XIII (repo plan_lo_13).
// Publiczne:
//   POST /zgloszenie {szkola, skrot, imie, nazwisko, przedmioty}  – limit 10/dzień z jednego adresu
//   POST /uwaga {szkola, rodzaj, tresc, strona}  – zgłoszenie błędu / propozycja (ten sam limit)
//   GET  /zgloszenia?od=<ms>[&szkola=<id>|*]  – zgłoszenia nowsze niż „od” (bez „szkola” – tylko LO XIII, dla starej strony)
//   GET  /decyzje?od=<ms>[&szkola=<id>|*]     – decyzje z panelu nowsze niż „od”
// Panel (konto + hasło):
//   POST /admin/login    {login, haslo}  → {login, szkoly, token}   albo  {token} → odświeżenie sesji
//   Moderacja (decyzja/uwagi/uwaga-usun) autoryzowana TOKENEM sesji; hasło wysyłane tylko przy logowaniu.
//   Zmiana hasła unieważnia wszystkie sesje danego konta (wylogowanie na wszystkich urządzeniach).
//   POST /admin/decyzja  {login, haslo, szkola, id, decyzja: zatwierdz|odrzuc|usun|sprzeciw|sprzeciw-cofnij, skrot, osoba}
//   POST /admin/haslo    {login, haslo, nowe}
//   POST /admin/uwagi    {login, haslo}                 → zgłoszenia błędów/propozycji ze szkół konta
//   POST /admin/uwaga-usun {login, haslo, id}          – „załatwione”: usuwa zgłoszenie
//   POST /admin/konta    {login, haslo, akcja: lista|zapisz|usun, konto, nowe, szkoly}  – tylko konto z dostępem do wszystkich szkół („*”)
// Bez „login” – konto „piotr” (zgodność ze starym panelem LO XIII).
// Nie zapisujemy adresów IP – tylko ich skrót (hash) z datą, na potrzeby limitów.
const ORIGINS = ["https://pieterekxd123.github.io"];
const DAY = 86400;
const MASTER = "piotr";
const ID_RE = /^[a-z0-9]{2,12}$/;
const SESS_TTL = 30 * DAY;   // ważność tokenu sesji panelu

function cors(origin) {
  return {
    "Access-Control-Allow-Origin": ORIGINS.includes(origin) ? origin : ORIGINS[0],
    "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "86400",
    "Vary": "Origin",
  };
}
const json = (obj, status, h) =>
  new Response(JSON.stringify(obj), { status, headers: { ...h, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" } });
const clean = (s, n) => String(s ?? "").replace(/[\u0000-\u001f\u007f<>"\x60]/g, "").replace(/\s+/g, " ").trim().slice(0, n);
const school = s => (ID_RE.test(String(s || "")) ? String(s) : "lo13");

async function sha(s, len = 32) {
  const b = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(b)].slice(0, len).map(x => x.toString(16).padStart(2, "0")).join("");
}
const passHash = p => sha("lo13-admin|" + p);
const ipKey = async (req, tag, period) =>
  tag + ":" + period + ":" + (await sha("lo13|" + period + "|" + (req.headers.get("CF-Connecting-IP") || "?"), 12));

async function bump(env, key, limit, ttl) {
  const n = +(await env.ZGL.get(key)) || 0;
  if (n >= limit) return false;
  await env.ZGL.put(key, String(n + 1), { expirationTtl: ttl });
  return true;
}

async function listSince(env, prefix, od, szkola) {
  const out = [];
  let cursor;
  do {
    const r = await env.ZGL.list({ prefix, cursor });
    for (const k of r.keys) {
      if (+k.name.slice(prefix.length).split("-")[0] <= od) continue;
      const v = await env.ZGL.get(k.name);
      if (!v) continue;
      const o = JSON.parse(v);
      o.szkola = school(o.szkola);
      if (szkola === "*" || o.szkola === szkola) out.push(o);
    }
    cursor = r.list_complete ? undefined : r.cursor;
  } while (cursor);
  return out.sort((a, b) => a.ts - b.ts);
}

async function accounts(env) {
  const raw = await env.ZGL.get("konta");
  if (raw) return JSON.parse(raw);
  // pierwsze uruchomienie: dotychczasowe hasło panelu LO XIII staje się kontem z dostępem do wszystkich szkół
  const old = await env.ZGL.get("admin:hash");
  const k = old ? { [MASTER]: { h: old, szkoly: ["*"] } } : {};
  if (old) await env.ZGL.put("konta", JSON.stringify(k));
  return k;
}

async function newSession(env, login, all) {
  const raw = [...crypto.getRandomValues(new Uint8Array(32))].map(x => x.toString(16).padStart(2, "0")).join("");
  // w KV trzymamy tylko hash tokenu (jak hasła) + „ph” = kawałek hashu hasła; zmiana hasła → ph się nie zgadza → sesja nieważna
  await env.ZGL.put("sess:" + await sha(raw), JSON.stringify({ login, ph: all[login].h.slice(0, 16), exp: Date.now() + SESS_TTL * 1000 }), { expirationTtl: SESS_TTL });
  return raw;
}
async function sessionLogin(env, token, all) {
  if (!token) return null;
  const v = await env.ZGL.get("sess:" + await sha(String(token)));
  if (!v) return null;
  const s = JSON.parse(v);
  if ((s.exp && s.exp < Date.now()) || !all[s.login] || s.ph !== all[s.login].h.slice(0, 16)) return null;
  return s.login;
}

async function auth(env, req, b) {
  const all = await accounts(env);
  // ścieżka tokenu: moderacja bez hasła (nieważny/wygasły token NIE liczy się do limitu nieudanych logowań)
  if (b.token && !b.haslo) {
    const login = await sessionLogin(env, b.token, all);
    if (login) return { login, acc: all[login], all, viaToken: true };
    return { err: "sesja" };
  }
  // ścieżka hasła
  const hour = new Date().toISOString().slice(0, 13);
  const fk = await ipKey(req, "fail", hour);
  if ((+(await env.ZGL.get(fk)) || 0) >= 10) return { err: "limit" };
  const login = clean(b.login || MASTER, 30).toLowerCase();
  const acc = all[login];
  const ok = acc && b.haslo && (await passHash(String(b.haslo))) === acc.h;
  if (!ok) {
    await env.ZGL.put(fk, String((+(await env.ZGL.get(fk)) || 0) + 1), { expirationTtl: 7200 });
    return { err: "zle" };
  }
  return { login, acc, all, viaToken: false };
}
const can = (acc, s) => acc.szkoly.includes("*") || acc.szkoly.includes(s);

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const origin = req.headers.get("Origin") || "";
    const h = cors(origin);
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: h });
    const path = url.pathname;

    if (req.method === "POST") {
      if (!ORIGINS.includes(origin)) return json({ ok: false, error: "Niedozwolone źródło." }, 403, h);
      if ((+req.headers.get("Content-Length") || 0) > 4000) return json({ ok: false, error: "Za dużo danych." }, 413, h);
      let b;
      try { b = await req.json(); } catch { return json({ ok: false, error: "Błędne dane." }, 400, h); }

      if (path === "/zgloszenie") {
        if (b.www) return json({ ok: true }, 200, h); // pułapka na boty
        const rec = { szkola: school(b.szkola), skrot: clean(b.skrot, 6), imie: clean(b.imie, 40), nazwisko: clean(b.nazwisko, 60), przedmioty: clean(b.przedmioty, 150) };
        if (!rec.skrot || !rec.imie || !rec.nazwisko) return json({ ok: false, error: "Uzupełnij skrót, imię i nazwisko." }, 400, h);
        if (!(await bump(env, await ipKey(req, "rl", new Date().toISOString().slice(0, 10)), 10, 2 * DAY)))
          return json({ ok: false, error: "Za dużo zgłoszeń z tego urządzenia – spróbuj jutro." }, 429, h);
        const ts = Date.now(), id = ts + "-" + crypto.randomUUID().slice(0, 8);
        await env.ZGL.put("z:" + id, JSON.stringify({ id, ts, ...rec }), { expirationTtl: 90 * DAY });
        return json({ ok: true }, 200, h);
      }

      if (path === "/uwaga") {
        if (b.www) return json({ ok: true }, 200, h);
        const RODZ = ["blad-planu", "blad-strony", "propozycja", "inne"];
        const rec = { szkola: school(b.szkola), rodzaj: RODZ.includes(b.rodzaj) ? b.rodzaj : "inne",
          tresc: String(b.tresc ?? "").replace(/[\u0000-\u0009\u000b-\u001f\u007f<>\x60]/g, "").trim().slice(0, 1000), strona: clean(b.strona, 30) };
        if (rec.tresc.length < 5) return json({ ok: false, error: "Opisz krótko, o co chodzi." }, 400, h);
        if (!(await bump(env, await ipKey(req, "rl", new Date().toISOString().slice(0, 10)), 10, 2 * DAY)))
          return json({ ok: false, error: "Za dużo zgłoszeń z tego urządzenia – spróbuj jutro." }, 429, h);
        const ts = Date.now(), id = ts + "-" + crypto.randomUUID().slice(0, 8);
        await env.ZGL.put("u:" + id, JSON.stringify({ id, ts, ...rec }), { expirationTtl: 90 * DAY });
        return json({ ok: true }, 200, h);
      }

      if (path.startsWith("/admin/")) {
        const a = await auth(env, req, b);
        if (a.err === "limit") return json({ ok: false, error: "Za dużo błędnych prób – spróbuj za godzinę." }, 429, h);
        if (a.err === "sesja") return json({ ok: false, error: "Sesja wygasła – zaloguj się ponownie." }, 401, h);
        if (a.err) return json({ ok: false, error: "Błędny login lub hasło." }, 401, h);
        const { login, acc, all } = a;

        if (path === "/admin/login") {
          const token = a.viaToken ? b.token : await newSession(env, login, all);   // token: odśwież; hasło: nowa sesja
          return json({ ok: true, login, szkoly: acc.szkoly, token }, 200, h);
        }

        if (path === "/admin/haslo") {
          const nowe = String(b.nowe || "");
          if (nowe.length < 8) return json({ ok: false, error: "Nowe hasło musi mieć co najmniej 8 znaków." }, 400, h);
          all[login].h = await passHash(nowe);
          await env.ZGL.put("konta", JSON.stringify(all));
          if (login === MASTER) await env.ZGL.put("admin:hash", all[login].h);
          const token = await newSession(env, login, all);   // stare sesje tego konta przestają działać
          return json({ ok: true, token }, 200, h);
        }

        if (path === "/admin/decyzja") {
          const decyzja = String(b.decyzja || "");
          const szkola = school(b.szkola);
          if (!can(acc, szkola)) return json({ ok: false, error: "To konto nie ma dostępu do tej szkoły." }, 403, h);
          if (!["zatwierdz", "odrzuc", "usun", "sprzeciw", "sprzeciw-cofnij"].includes(decyzja)) return json({ ok: false, error: "Nieznana decyzja." }, 400, h);
          const rec = { szkola, zgloszenie: clean(b.id, 40), decyzja, skrot: clean(b.skrot, 6), osoba: clean(b.osoba, 100), kto: login };
          if (!rec.skrot) return json({ ok: false, error: "Brak skrótu." }, 400, h);
          const ts = Date.now(), id = ts + "-" + crypto.randomUUID().slice(0, 8);
          await env.ZGL.put("d:" + id, JSON.stringify({ id, ts, ...rec }), { expirationTtl: 90 * DAY });
          return json({ ok: true }, 200, h);
        }

        if (path === "/admin/uwagi") {
          const all = await listSince(env, "u:", 0, "*");
          return json({ ok: true, uwagi: all.filter(u => can(acc, u.szkola)).reverse() }, 200, h);
        }
        if (path === "/admin/uwaga-usun") {
          const id = clean(b.id, 40);
          const v = await env.ZGL.get("u:" + id);
          if (!v) return json({ ok: true }, 200, h);
          if (!can(acc, school(JSON.parse(v).szkola))) return json({ ok: false, error: "To konto nie ma dostępu do tej szkoły." }, 403, h);
          await env.ZGL.delete("u:" + id);
          return json({ ok: true }, 200, h);
        }

        if (path === "/admin/konta") {
          if (!acc.szkoly.includes("*")) return json({ ok: false, error: "Kontami zarządza tylko konto z dostępem do wszystkich szkół." }, 403, h);
          const akcja = String(b.akcja || "lista");
          const list = () => Object.entries(all).map(([k, v]) => ({ login: k, szkoly: v.szkoly })).sort((x, y) => x.login.localeCompare(y.login));
          if (akcja === "lista") return json({ ok: true, konta: list() }, 200, h);
          const konto = clean(b.konto, 30).toLowerCase();
          if (!/^[a-z0-9._-]{3,30}$/.test(konto)) return json({ ok: false, error: "Login: 3–30 znaków, małe litery, cyfry, . _ -" }, 400, h);
          // tylko konto główne może ruszać konto główne i inne konta „wszystkie szkoły” oraz nadawać „*”
          if (login !== MASTER) {
            if (konto === MASTER || (all[konto] && all[konto].szkoly.includes("*")))
              return json({ ok: false, error: "Tego konta może zmieniać tylko konto główne." }, 403, h);
            if (akcja === "zapisz" && Array.isArray(b.szkoly) && b.szkoly.map(String).includes("*"))
              return json({ ok: false, error: "Dostęp do wszystkich szkół może nadać tylko konto główne." }, 403, h);
          }
          if (akcja === "usun") {
            if (konto === login) return json({ ok: false, error: "Nie możesz usunąć własnego konta." }, 400, h);
            delete all[konto];
          } else if (akcja === "zapisz") {
            const szk = [...new Set((Array.isArray(b.szkoly) ? b.szkoly : []).map(String).filter(s => s === "*" || ID_RE.test(s)))];
            if (!szk.length) return json({ ok: false, error: "Wybierz co najmniej jedną szkołę." }, 400, h);
            const nowe = String(b.nowe || "");
            if (!all[konto] && nowe.length < 8) return json({ ok: false, error: "Hasło nowego konta: co najmniej 8 znaków." }, 400, h);
            if (nowe && nowe.length < 8) return json({ ok: false, error: "Hasło: co najmniej 8 znaków." }, 400, h);
            if (konto === login && !szk.includes("*")) return json({ ok: false, error: "Nie odbieraj sobie dostępu do wszystkich szkół." }, 400, h);
            all[konto] = { h: nowe ? await passHash(nowe) : all[konto].h, szkoly: szk };
          } else return json({ ok: false, error: "Nieznana akcja." }, 400, h);
          await env.ZGL.put("konta", JSON.stringify(all));
          return json({ ok: true, konta: list() }, 200, h);
        }
      }
      return json({ ok: false, error: "Nie znaleziono." }, 404, h);
    }

    const szk = url.searchParams.get("szkola");
    const filt = szk === "*" ? "*" : school(szk);
    if (req.method === "GET" && path === "/zgloszenia")
      return json({ ok: true, zgloszenia: await listSince(env, "z:", +(url.searchParams.get("od") || 0), filt) }, 200, h);
    if (req.method === "GET" && path === "/decyzje")
      return json({ ok: true, decyzje: (await listSince(env, "d:", +(url.searchParams.get("od") || 0), filt)).map(({ kto, ...r }) => r) }, 200, h);
    return json({ ok: false, error: "Nie znaleziono." }, 404, h);
  },
};
