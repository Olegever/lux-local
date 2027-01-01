"use strict";
// The dashboard of the inverter, phone first. Its name is kept in manifest.json. No external libraries, works offline.
{
const $ = (s, el = document) => el.querySelector(s);
const h = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null) continue;
    if (k === "class") e.className = v; else if (k === "html") e.innerHTML = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k != null) e.append(k.nodeType ? k : document.createTextNode(k));
  return e;
};
// keep a number with its unit ("109,8 А", "35 хв", "о 02:45") on one line
const nb = (v) => String(v).replace(/(\d) (?=\S)/g, "$1\u00a0").replace(/(^|\s)(о|до) (?=\d)/g, "$1$2\u00a0");
const NS = "http://www.w3.org/2000/svg";
const s = (tag, attrs = {}, text) => { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); if (text != null) e.textContent = text; return e; };
const esc = (x) => String(x).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const modeName = (v) => { const t = FIELDS.mode?.enum?.[v]; return t ? t[0].toUpperCase() + t.slice(1) : v == null ? "" : T`Режим ${v}`; };
// mode 0 is called "standby" by the inverter; with the grid feeding the house it means the current simply passes through
const modeTxt = () => (V("mode") === 0 && (sum("import_w_r", "import_w_s", "import_w_t") ?? 0) > 30 ? T("Напряму від мережі") : modeName(V("mode")));
const setText = (id, v) => { const e = $(id); if (e.textContent !== v) e.textContent = v; };   // no needless screen-reader announcements
const OFFGRID = new Set([64, 96, 128, 136, 192]);
const GROUPS = { grid: T("Мережа"), eps: "EPS", pv: "PV", battery: T("Батарея і заряд"), bms_modules: T("Модулі BMS"), energy: T("Енергія"),
  alarms: T("Аварії"), temperature: T("Температури"), generator: T("Генератор"), system: T("Система"), schedule: T("Розклади"),
  grid_export: T("Експорт і CT"), smartload: "Smart load / AC couple", clock: T("Годинник"), grid_code: T("Мережевий кодекс (захисти)") };
const SET_GROUPS = ["battery", "schedule", "eps", "grid_export", "smartload", "generator", "system", "clock", "grid_code"];
const RISK = { medium: T("середній ризик"), high: T("високий ризик") };
const CONF = { likely: T("ймовірно"), unknown: T("не з'ясовано") };

let FIELDS = {}, STATE = null, VIEW = "now";
const nf = (v, d = 0) => (v == null || Number.isNaN(v) ? "—" : Number(v).toLocaleString(LOCALE, { minimumFractionDigits: d, maximumFractionDigits: d }));
const pw = (w) => (w == null ? "—" : Math.abs(w) >= 1000 ? nf(w / 1000, 1) + T(" кВт") : nf(w) + T(" Вт"));
const V = (k) => STATE?.values?.[k];
const S = (k) => STATE?.settings?.[k];
const sum = (...ks) => { let t = 0, any = false; for (const k of ks) { const x = V(k); if (typeof x === "number") { t += x; any = true; } } return any ? t : null; };
const hm = (t) => new Date(t * 1000).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
const dt = (t) => new Date(t * 1000).toLocaleString(LOCALE, { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
const decs = (f) => (f?.scale && f.scale < 1 ? Math.round(-Math.log10(f.scale)) : 0);
const UNITS = { V: T("В"), W: T("Вт"), kW: T("кВт"), kWh: T("кВт·год"), A: T("А"), mA: T("мА"), Ah: T("А·год"), Hz: T("Гц"), s: T("с"), ms: T("мс"), h: T("год"), min: T("хв"),
  day: T("дн"), VA: T("ВА"), var: T("вар"), "mΩ": T("мОм"), C: "°C" };
const unitUk = (u) => (u ? UNITS[u] ?? u : "");
// the plural of the page's language: pl(5, "випадок", "випадки", "випадків") -> "випадків"
const pl = (n, one, few, many) => { if (!UK) return Math.abs(n) === 1 ? one : many; const a = Math.abs(n) % 100, b = a % 10; return a > 10 && a < 20 ? many : b === 1 ? one : b >= 2 && b <= 4 ? few : many; };
const commas = (txt) => (UK ? String(txt ?? "").replace(/(\d)\.(\d)/g, "$1,$2") : String(txt ?? ""));
const fName = (f) => (UK ? f?.name_uk : f?.name_en);          // the name of a register
// phase limits = the inverter's own grid-connect window (H25/H26), sent by the gateway
const LIM = () => STATE?.limits || { low: 195, high: 253, dead: 50, hyst: 5, reconnect_s: null };
// age of the newest reading, measured on the server's clock (phone and PC clocks may differ)
let RX = 0;
const age = () => (STATE?.t == null ? 1e9 : (STATE.now ?? Date.now() / 1000) - STATE.t + (Date.now() / 1000 - RX));
const STALE_S = 45, DEAD_S = 120;
// Where the chain is broken. "nopc": the phone hears nothing from the PC gateway (phone offline, Tailscale down,
// PC off, a page restored from the browser's cache). "noinv": the gateway is up but the dongle does not answer.
// In both cases the numbers on screen are old and are covered, so they cannot be taken for the current state.
// The dongle often goes silent for some seconds: until DEAD_S the last figures stay, dimmed and marked as old ("stale").
let SSE_ERR = true;
const PC_QUIET_S = 35;                       // the gateway sends something at least every 20 s
let WOKE = 0;                                // the page has just come back and waits for the first reading
const hung = () => !!(STATE?.status || {}).hung;      // the dongle closes every connection until somebody pulls it out
const relinking = () => (STATE?.status || {}).link !== "online";
function conn() {
  const quiet = Date.now() / 1000 - RX;
  if (navigator.onLine !== false && Date.now() - WOKE < 4000) return "stale";
  if (navigator.onLine === false || SSE_ERR || quiet > PC_QUIET_S) return "nopc";
  if (age() > DEAD_S || hung()) return "noinv";
  return relinking() || age() > STALE_S ? "stale" : "live";
}
const agoTxt = (sec) => { sec = Math.max(0, Math.round(sec)); if (sec < 90) return T`${sec} с`; const m = Math.round(sec / 60); return m < 60 ? T`${m} хв` : m < 2880 ? T`${Math.floor(m / 60)} год ${m % 60} хв` : T`${Math.round(m / 1440)} дн`; };
const codeInfo = (a) => CODES[a.code] || { code: a.code, title: a.text || a.code, meaning: "", action: "", kind: a.kind, severity: a.kind === "fault" ? "fault" : "warn" };
// request sequencing: a slow old response must not overwrite a newer one
const SEQ = {};
const seqNext = (k) => (SEQ[k] = (SEQ[k] || 0) + 1);
const seqIs = (k, n) => SEQ[k] === n;
// tooltip: a mouse hides it on leave; a finger tap keeps it until the next tap elsewhere or a scroll
let tipHide = null;
function hideTip() { $("#tip").hidden = true; if (tipHide) { const f = tipHide; tipHide = null; f(); } }
function placeTip(ev, r, html, hide) {
  const tip = $("#tip");
  if (tipHide && tipHide !== hide) { const f = tipHide; tipHide = null; f(); }
  tipHide = hide || null;
  tip.innerHTML = html; tip.hidden = false;
  tip.style.left = Math.min(innerWidth - tip.offsetWidth - 8, Math.max(8, ev.clientX - tip.offsetWidth / 2)) + "px";
  tip.style.top = Math.max(8, r.top - tip.offsetHeight - 6) + "px";
}
const onLeave = (fn) => (ev) => { if (ev.pointerType !== "touch") fn(); };
document.addEventListener("pointerdown", (ev) => { if (!ev.target.closest?.(".tipzone")) hideTip(); }, true);
addEventListener("scroll", () => { if (!$("#tip").hidden) hideTip(); }, { passive: true });
// local day boundaries that survive daylight-saving changes (a day is not always 86400 s)
const dayStart = (t, back = 0) => { const d = new Date(t * 1000); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() - back); return d.getTime() / 1000; };

function fmtField(f, v) {
  if (v == null) return "—";
  if (f.key === "lcd_password") return "••••";
  if (typeof v === "boolean") return v ? T("так") : T("ні");
  if (Array.isArray(v)) return T("сирі слова: ") + v.join(" ");
  if (f.enum && f.enum[v] != null) return `${f.enum[v]} (${v})`;
  if (typeof v === "number") return nf(v, decs(f)) + (f.unit && f.unit !== "hh:mm" ? " " + unitUk(f.unit) : "");
  return String(v);
}

// the session ended (logged out elsewhere, password reset): cover the numbers and go to the login page, keeping the open section
function toLogin() { $("#content").hidden = true; STATE = null; location.replace("/login" + location.hash); }
async function api(path) { const r = await fetch(path, { cache: "no-store" }); if (r.status === 401) toLogin(); if (!r.ok) throw new Error(r.status); return r.json(); }

// ---------- derived picture of "now" ----------
function now() {
  const pv = sum("pv1_w", "pv2_w", "pv3_w") ?? 0;
  const imp = sum("import_w_r", "import_w_s", "import_w_t") ?? 0, exp = sum("export_w_r", "export_w_s", "export_w_t") ?? 0;
  const chg = V("bat_charge_w") ?? 0, dis = V("bat_discharge_w") ?? 0;
  const mode = V("mode"), off = OFFGRID.has(mode);
  const eps = sum("eps_w_r", "eps_w_s", "eps_w_t") ?? 0;
  const home = off ? eps : (V("load_w") ?? 0);
  const ph = [["R", "grid_v_r"], ["S", "grid_v_s"], ["T", "grid_v_t"]].map(([n, k]) => ({ n, v: V(k) }));
  const live = ph.filter((p) => p.v > 150).length;
  const floor = (off ? S("eps_eod_soc") : S("eod_soc")) ?? 10;
  const kwhTo = (to) => (V("bat_capacity_ah") ?? 0) * (V("bat_v") ?? 51.2) * Math.max(0, (V("soc") ?? 0) - to) / 100 / 1000;
  const kwh = kwhTo(floor);
  // the floor that counts without grid; the on-grid floor (eod_soc) only says when the house goes back to the grid
  const resFloor = S("eps_eod_soc") ?? 10, kwhRes = kwhTo(resFloor), avgDis = avg5("dis", dis, 80), avgEps = avg5("eps", eps, 0);
  // time to full: target is the grid-charge stop SOC while charging from the grid, else the general stop SOC
  const gridChg = [32, 40].includes(mode) || (chg > 80 && imp > 300 && pv < chg);
  const target = Math.min(100, (gridChg ? S("ac_chg_stop_soc") : S("stop_chg_soc")) ?? 100);
  const soc = V("soc") ?? 0, avgChg = avg5("chg", chg, 80);
  const toFull = (V("bat_capacity_ah") ?? 0) * (V("bat_v") ?? 51.2) * Math.max(0, target - soc) / 100 / 1000;
  const chgEta = avgChg > 80 && soc < target ? (toFull * 1000) / avgChg : null;
  return { pv, imp, exp, chg, dis, mode, off, eps, home, ph, live, floor, kwh, eta: avgDis > 80 && kwh > 0 ? (kwh * 1000) / avgDis : null, avgDis,
    resFloor, kwhRes, avgEps, outEta: !off && avgEps > 30 ? (kwhRes * 1000) / avgEps : null, target, toFull, chgEta, gridChg };
}
// power averaged over the last 5 minutes, so the time estimates don't jump with every reading; starts anew below `min`
const AVG = {};
function avg5(name, w, min) {
  const b = (AVG[name] ??= []), t = STATE?.t ?? Date.now() / 1000;
  if (min && w <= min) { b.length = 0; return 0; }
  if (!b.length || b[b.length - 1][0] !== t) b.push([t, w]);
  while (b[0][0] < t - 300) b.shift();
  return b.reduce((a, x) => a + x[1], 0) / b.length;
}
const at = (hours) => new Date(Date.now() + hours * 3600e3).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
const chgTxt = (n) => (n.chgEta != null ? T`до ${n.target} % ~${dur(n.chgEta)} (о ${at(n.chgEta)})` : "");
const days = (n) => pl(n, T("добу"), T("доби"), T("діб"));
const dur = (h) => { if (h == null) return ""; if (h >= 48) return `${Math.round(h / 24)} ${days(Math.round(h / 24))}`; const m = Math.max(1, Math.round(h * 60)); return m >= 60 ? T`${Math.floor(m / 60)} год${m % 60 ? T` ${m % 60} хв` : ""}` : T`${m} хв`; };

// Frequent grid <-> backup switching: each one clicks the relay and briefly drops the EPS output.
function switchWarn() {
  const sw = STATE?.switches;
  if (!sw || !(sw.flapping || sw.hour >= sw.warn_at)) return null;
  const n = now(), lim = LIM();
  const worst = n.ph.filter((p) => p.v != null && p.v > lim.dead).sort((a, b) => a.v - b.v)[0];
  const rc = lim.reconnect_s;
  return { code: T("ПЕР"), title: T`Часті перемикання: ${sw.hour} ${pl(sw.hour, T("раз"), T("рази"), T("разів"))} за годину`, severity: "warn",
    meaning: T("Інвертор раз у раз відключається від мережі й підключається знову. Кожне перемикання — клацання реле і короткий провал напруги на виході EPS; реле зношується.") +
      (worst ? T` Найнижча фаза зараз: ${worst.n} ${nf(worst.v)} В (інвертор підключається від ${nf(lim.low)} В).` : ""),
    action: T("Зменште навантаження на фазі з найнижчою напругою (наприклад, зарядку авто — до 16 А або на іншу фазу) і не заряджайте батарею з мережі одночасно.") +
      (rc != null && rc < 300 ? T` Час повторного підключення зараз ${rc} с — якщо збільшити до 300 с, перемикань стане менше.` : "") };
}

// One sentence on whether all is well. Power and charge are not repeated here: the diagram right below shows them.
function finding(n) {
  if (hung()) return [T("Донгл завис"), T("Вийміть донгл з інвертора на 10 секунд і вставте знову. Шлюз підключиться сам.")];
  if (relinking() && age() <= DEAD_S) return [T("Перепідключаюся до інвертора"), T("Зв'язок перервався, шлюз відновлює його сам.")];
  if (relinking() || age() > DEAD_S) return [T("Немає зв'язку з інвертором"), STATE.t ? T`Останні дані о ${hm(STATE.t)}. Шлюз сам перепідключається.` : T("Шлюз підключається до донгла…")];
  if (V("soc") == null && V("mode") == null) return [T("Чекаю на перші дані"), T("Шлюз на зв'язку з інвертором, але показників ще немає.")];
  const al = (STATE.alarms || []).map(codeInfo), lim = LIM(), join = (...x) => x.filter(Boolean).join(". ");
  const fault = al.find((c) => c.severity === "fault");
  if (fault) return [T`Аварія: ${fault.title.replace(/^.(?!\p{Lu})/u, (x) => x.toLowerCase())}`, `${fault.code}. ${fault.action || T("Подробиці в «Аварії»")}`];
  const warn = al.find((c) => c.severity === "warn"), sw = switchWarn();
  const rest = n.dis < 60 && n.chg < 60 ? T`Батарея відпочиває, у запасі ${nf(V("soc"))} %` : "";
  if (sw && !n.off) { const h1 = STATE.switches.hour, d1 = STATE.switches.today; return [T("Мережа нестабільна: часті перемикання"), join(T`${h1} ${pl(h1, T("перемикання"), T("перемикання"), T("перемикань"))} за годину, ${d1} сьогодні`)]; }
  if (n.off) {
    const since = OUT?.backupSince ? T`На резерві ${durS(Date.now() / 1000 - OUT.backupSince)}` : "";
    if (n.live > 0) {
      const bad = n.ph.filter((p) => p.v != null && (p.v < lim.low || p.v > lim.high));
      return [T("Дім на резерві: мережа нестабільна"), join(since, bad.length ? T`Поза межами ${nf(lim.low)}–${nf(lim.high)} В: ` + bad.map((p) => T`${p.n} ${nf(p.v)} В`).join(", ") : T("Інвертор чекає стабільної напруги"))];
    }
    return [T("Мережі немає, дім на резерві"), since];
  }
  const dead = n.ph.filter((p) => p.v != null && p.v < 50);
  if (dead.length && n.live) return [T`Немає фази ${dead.map((p) => p.n).join(", ")}`, T("Інші фази є")];
  const low = n.ph.filter((p) => p.v > lim.dead && p.v < lim.low + lim.hyst), gw = al.find((c) => c.severity === "grid");
  const tail = low.length ? T`Низька напруга: ${low.map((p) => T`${p.n} ${nf(p.v)} В`).join(", ")}` : gw ? `${gw.code} ${gw.title.replace(/^.(?!\p{Lu})/u, (x) => x.toLowerCase())}` : "";
  if (n.chg > 100 && Math.max(n.pv, n.imp) > 100) return [n.pv >= n.imp ? T("Сонце заряджає батарею") : T("Батарея заряджається від мережі"), join(n.chgEta != null ? T`До ${n.target} % ще ~${dur(n.chgEta)} (о ${at(n.chgEta)})` : "", tail)];
  if (n.pv > 100 && n.exp > 100) return [T("Сонце віддає надлишок у мережу"), tail];
  // the biggest source first; another one is named only when it carries a fifth of the load or more
  const from = [[T("сонця"), n.pv], [T("батареї"), n.dis], [T("мережі"), n.imp]].sort((a, b) => b[1] - a[1]), all = from.reduce((a, x) => a + x[1], 0);
  if (from[0][1] > 100) {
    const names = from.filter((x) => x[1] >= all / 5).map((x) => x[0]);
    return [T`Дім живиться від ${names.length > 2 ? T("сонця, батареї і мережі") : names.join(T(" і "))}`,
      tail || (n.eta && names.includes(T("батареї")) ? T`До ${n.floor} % вистачить приблизно на ${dur(n.eta)}` : rest) || T("Мережа є на всіх фазах")];
  }
  return warn ? [T`Попередження: ${warn.title.replace(/^.(?!\p{Lu})/u, (x) => x.toLowerCase())}`, join(warn.code, tail)] : [T("Усе спокійно"), tail || rest || T("Мережа є на всіх фазах")];
}

// ---------- header ----------
function renderHeader() {
  if (!STATE) return;
  const c = conn(), off = c === "nopc" || c === "noinv";
  const fr = $("#fresh");
  const warning = $("#staleBlocks"), stale = STATE.stale_blocks || [], unsaved = (STATE.status || {}).storage;
  if (warning) {
    warning.hidden = off || !(stale.length || unsaved);
    warning.textContent = [unsaved && T`Історія не записується: ${unsaved.error}`, stale.length && T("Частина даних давно не оновлювалася") + " (" + stale.join(", ") + ")"].filter(Boolean).join(". ");
  }
  const [cls, txt, tm] = c === "nopc" ? ["dead", T("без зв'язку з ПК")] : c === "noinv" ? ["dead", T("без інвертора")]
    : c === "stale" ? ["stale", T("застаріло"), `, ${hm(STATE.t)}`] : ["", STATE.demo ? T("демо-дані") : T("наживо"), `, ${hm(STATE.t)}`];
  if (STATE.demo) $("#exit").hidden = $("#nAsk").hidden = true;      // a demo has no login to leave and sends nothing to a phone
  document.body.classList.toggle("stale", cls !== ""); if (STATE) homeLine();
  document.body.classList.toggle("offline", off);
  if (!off) document.body.classList.remove("peek");
  const ov = $("#offline");
  ov.hidden = !off;
  if (SHEET) { if (off && !document.body.classList.contains("peek")) closeSheet(); else renderSheet(); }   // old figures must not stay open over the cover
  if (off) {
    const last = STATE.t ? T`Останні дані о ${hm(STATE.t)} — ${agoTxt(age())} тому. Цифри нижче — не поточний стан.`
      : T("Від запуску шлюзу донгл ще не віддав жодних даних, тож показати нічого.");
    $("#offPeek").hidden = !STATE.t;
    setText("#offTitle", c === "nopc" ? T("Немає зв'язку з шлюзом") : hung() ? T("Донгл завис") : T("Шлюз не бачить інвертор"));
    setText("#offSub", c === "nopc"
      ? T`${navigator.onLine === false ? T("Телефон без інтернету. ") : T("Телефон не отримує даних від ПК (Tailscale, ПК або його мережа). ")}${last} Перепідключаюся…`
      : hung() ? T`Донгл є в мережі, але відхиляє кожне підключення. ${last} Вийміть донгл з інвертора на 10 секунд і вставте знову. Шлюз підключиться сам.`
      : T`Шлюз на ПК працює, але донгл не відповідає. ${last} Шлюз сам перепідключається${age() > 1800 || !STATE.t ? T("; якщо це триває довго — вимкніть і ввімкніть живлення донгла") : ""}.`);
    $("#offPeek").textContent = document.body.classList.contains("peek") ? T("Сховати старі дані") : T("Показати останні дані");
  }
  const al = (STATE.alarms || []).filter((a) => codeInfo(a).severity !== "grid"), cnt = al.length + (switchWarn() ? 1 : 0), bad = al.some((a) => a.kind === "fault");
  for (const b of document.querySelectorAll(".badge")) { b.hidden = !cnt; b.textContent = cnt; b.className = "badge" + (bad ? " bad" : ""); b.setAttribute("aria-label", T`активних: ${cnt}`); }
  fr.className = "pill " + cls; fr.replaceChildren(h("i"), h("span", {}, txt, tm ? h("span", { class: "pt" }, tm) : null));
}

// ---------- icons ----------
// One family, chosen by the user on 22.12.2026: a line with a gradient, round ends. Two fields: 48 (line 3.2) and 24 (line 1.7).
// c: the role that gives the colours; they are written once per theme in app.css (--i-…).
const GLYPH = {
  sun: { c: "sun", d: "M15.5 24a8.5 8.5 0 1 0 17 0a8.5 8.5 0 1 0 -17 0zM38 24L43 24M33.9 33.9L37.4 37.4M24 38L24 43M14.1 33.9L10.6 37.4M10 24L5 24M14.1 14.1L10.6 10.6M24 10L24 5M33.9 14.1L37.4 10.6" },
  battery: { c: "battery", d: "M17 10h14a5 5 0 0 1 5 5v22a5 5 0 0 1 -5 5h-14a5 5 0 0 1 -5 -5v-22a5 5 0 0 1 5 -5zM20 6h8", level: [16.5, 14.5, 15, 23, 2], bolt: "M26 15l-9 11.500h6l-1.500 7.500 9.500-12h-6.200z" },
  inverter: { c: "inverter", d: "M16 6h16a5 5 0 0 1 5 5v21a5 5 0 0 1 -5 5h-16a5 5 0 0 1 -5 -5v-21a5 5 0 0 1 5 -5zM17.5 12h7a1.5 1.5 0 0 1 1.5 1.5v4a1.5 1.5 0 0 1 -1.5 1.5h-7a1.5 1.5 0 0 1 -1.5 -1.5v-4a1.5 1.5 0 0 1 1.5 -1.5zM31.5 15.5v.1M17 37v5M24 37v5M31 37v5M17 27h14" },
  grid: { c: "grid", d: "M20.8 7h6.4M20.8 7 14 41M27.2 7 34 41M10 15h28M13 23h22M10 15v3.5M38 15v3.5M18 23l14 9M30 23l-14 9M16 32l17 9M32 32l-17 9" },
  home: { c: "home", d: "M7 23.5 24 9l17 14.5M11.5 20v18a3 3 0 0 0 3 3h19a3 3 0 0 0 3-3V20M20 41V31h8v10" },
  alarm: { b: 24, c: "alarm", d: "M12 4 21 19.5H3zM12 10v4.5M12 17v.1" },
  navbat: { b: 24, c: "blue", d: "M4.5 6.8h13a2 2 0 0 1 2 2v6.4a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2V8.8a2 2 0 0 1 2-2zM21.8 10.6v2.8" },
  bell: { b: 24, c: "blue", d: "M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 1.5h-15zM10 20.8h4M12 3v2" },
  charge: { b: 24, c: "battery", d: "M4.5 14.5v4a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-4M12 3.5v11.5M7.8 11l4.2 4.2 4.2-4.2" },
  data: { b: 24, c: "blue", d: "M4 4.5h16v15H4zM4 9h16M4 14.2h16M10 9v10.5" },
  discharge: { b: 24, c: "battery", d: "M4.5 14.5v4a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-4M12 15.2V3.7M7.8 7.9 12 3.7l4.2 4.2" },
  eps: { c: "home", d: "M6 23 24 8l18 15M11 20v12M37 20v12M24 21l9 3.3v6.2c0 5-3.5 8.5-9 10.5-5.5-2-9-5.5-9-10.5v-6.2zM25 26l-3.5 5h5L23 36" },
  events: { b: 24, c: "blue", d: "M4 5h16v15H4zM4 9.5h16M7.5 13h5M7.5 16.3h8M8 3v3.5M16 3v3.5" },
  fullscreen: { b: 24, c: "blue", d: "M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5" },
  gridload: { c: "home", d: "M6 23 24 8l18 15M11 20v18a3 3 0 0 0 3 3h5M37 20v18a3 3 0 0 1-3 3h-5M17.5 25.5h13v3.5a6.5 6.5 0 0 1-13 0zM21 21v4.5M27 21v4.5M24 35.5V42" },
  history: { b: 24, c: "blue", d: "M4 13l4.7-4.3 3.8 3L20 5.5M3.5 20.5h17" },
  navinv: { b: 24, c: "blue", d: "M7.5 3h9a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2h-9a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2zM5.5 8.5h13M5.5 12.5h13M9 18v3M12 18v3M15 18v3M15.5 10.5v.1" },
  logout: { b: 24, c: "blue", d: "M12 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h6M10 12h10.5M16.5 8l4 4-4 4" },
  now: { b: 24, c: "blue", d: "M13 2.8 4.8 13.4h6l-1 7.8 8.4-10.8h-6.1z" },
  outage: { b: 24, c: "alarm", d: "M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM6 18 18 6M12.8 7l-1.3 2M11.2 17l2.8-4" },
  settings: { b: 24, c: "blue", d: "M15 5.2a2.3 2.3 0 1 0 0 4.6 2.3 2.3 0 0 0 0-4.6zM9 14.2a2.3 2.3 0 1 0 0 4.6 2.3 2.3 0 0 0 0-4.6zM3.5 7.5h9.2M17.3 7.5h3.2M3.5 16.5h3.2M11.3 16.5h9.2" },
  system: { b: 24, c: "blue", d: "M21.18 10.52L21.18 13.48L18.78 13.73L18.02 15.57L19.54 17.44L17.44 19.54L15.57 18.02L13.73 18.78L13.48 21.18L10.52 21.18L10.27 18.78L8.43 18.02L6.56 19.54L4.46 17.44L5.98 15.57L5.22 13.73L2.82 13.48L2.82 10.52L5.22 10.27L5.98 8.43L4.46 6.56L6.56 4.46L8.43 5.98L10.27 5.22L10.52 2.82L13.48 2.82L13.73 5.22L15.57 5.98L17.44 4.46L19.54 6.56L18.02 8.43L18.78 10.27ZM12 8.9a3.1 3.1 0 1 0 0 6.2 3.1 3.1 0 0 0 0-6.2z" },
  charts: { b: 24, c: "blue", d: "M4 3.5V18a2.5 2.5 0 0 0 2.5 2.5H21M8 15.500l3.600-4.500 3.200 2.700L20 7" },
  energy: { b: 24, c: "blue", d: "M3.500 20.500h17M7 16.800v-4.600M12 16.800V6M17 16.800V9.300" },
  link: { b: 24, c: "alarm", d: "M2 8.500a15 15 0 0 1 20 0M5.500 12a10 10 0 0 1 13 0M9 15.500a5 5 0 0 1 6 0M12 19v.1M3 3l18 18" }
};
const ROLES = ["sun", "battery", "inverter", "grid", "home", "blue", "alarm", "off"];
// the gradients stand once in the page, outside of everything that is hidden: a hidden or repeated definition would leave icons without a line
document.body.insertAdjacentHTML("afterbegin", `<svg class="defs" width="0" height="0" style="position:absolute" aria-hidden="true"><defs>${[48, 24].flatMap((b) => ROLES.map((r) => `<linearGradient id="gi${b}-${r}" gradientUnits="userSpaceOnUse" x1="${b * 0.12}" y1="${b * 0.08}" x2="${b * 0.88}" y2="${b * 0.92}"><stop style="stop-color:var(--i-${r}-1)"/><stop offset="1" style="stop-color:var(--i-${r}-2)"/></linearGradient>`)).join("")}</defs></svg>`);
// the lines of an icon; o: role, soc (the charge inside the battery, %), bolt
function glyph(k, o = {}) {
  const g = GLYPH[k], b = g.b || 48, ink = `url(#gi${b}-${o.role || g.c})`, L = g.level;
  let s = `<path d="${g.d}" fill="none" stroke="${ink}" stroke-width="${b === 48 ? 3.2 : 1.7}" stroke-linecap="round" stroke-linejoin="round"/>`;
  if (o.soc != null && L) { const t = (L[3] * Math.max(4, Math.min(100, o.soc))) / 100; s += `<rect x="${L[0]}" y="${(L[1] + L[3] - t).toFixed(2)}" width="${L[2]}" height="${t.toFixed(2)}" rx="${Math.min(L[4], t / 2).toFixed(2)}" fill="${ink}"/>`; }
  if (o.bolt) s += `<path d="${g.bolt}" fill="${ink}"/>`;
  return s;
}
const gi = (k, o = {}) => `<svg class="gi${o.cls ? " " + o.cls : ""}" viewBox="0 0 ${GLYPH[k].b || 48} ${GLYPH[k].b || 48}" aria-hidden="true">${glyph(k, o)}</svg>`;
const LOW_SOC = 10;                                        // at or below this charge the battery is drawn in the colour of an alarm
for (const e of document.querySelectorAll("[data-gi]")) e.insertAdjacentHTML("afterbegin", gi(e.dataset.gi));
// ---------- energy flow ----------
// "2,7 кВт" -> 2,7 and a lighter unit
const q = (str) => { const m = /^(.*[\d—])[\s\u00a0]([^\d\s]+)$/.exec(String(str)); return m ? [nb(m[1]), h("small", {}, "\u00a0" + m[2])] : [nb(str)]; };
const PH = ["r", "s", "t"];
// a phase is always its letter on its own colour, everywhere in the app; any other line of a chart is a coloured dot
const isPh = (l) => /^[RST]$/.test(l), pb = (P) => `<i class="pb pb-${P}">${P}</i>`;
const mark = (l, c) => (isPh(l) ? h("i", { class: "pb pb-" + l }, l) : h("i", { class: "sw", style: `background:${c}` }));
const phL = (p) => mark(p.toUpperCase());
const vCls = (v) => { const lim = LIM(); return v == null ? "" : v < lim.dead ? "bad" : v < lim.low + lim.hyst || v > lim.high ? "warn" : ""; };

// The scheme is built once per width; a new reading only changes texts, drawings and wires, so that a tap, the focus and the running
// light survive it. One unit is one pixel, so the texts keep their size. The devices are drawn (ART), the wires are cables: one for the
// sun and the battery, three for the grid side, a phase each, in the colours the phases have on the charts. EPS stands under the inverter
// that feeds it, GRID on a tap between the inverter and the grid, the CT holds the three wires where the grid comes in.
let FG = null;
const OBJ = [["sun", T("Сонце")], ["bat", T("Батарея")], ["inv", T("Інвертор")], ["ct", "CT"], ["grid", T("Мережа")], ["eps", "EPS"], ["load", "GRID"]];
// drawings on a field of 96, light from the upper left; o.off: no energy, o.bad: something is wrong, o.soc and o.n: charge and modules
const FRAME = 'fill="url(#ar-case)" stroke="var(--ar-edge)"', SHADE = 'fill="var(--ar-shade)"';
const ART = {
  sun(o) {
    const at = (u, v) => `${(24 - 16 * v + 64 * u).toFixed(1)} ${(34 + 44 * v).toFixed(1)}`, quad = (a, b, c, d) => `M${at(a, c)}L${at(b, c)}L${at(b, d)}L${at(a, d)}z`;
    const cells = [1, 2, 3].map((i) => `M${at(i / 4, 0)}L${at(i / 4, 1)}`).join("") + [1, 2].map((i) => `M${at(0, i / 3)}L${at(1, i / 3)}`).join("");
    const rays = o.off ? "" : [...Array(10)].map((_, i) => { const x = Math.cos(i * 0.6283), y = Math.sin(i * 0.6283); return `M${(68 + x * 18).toFixed(1)} ${(22 + y * 18).toFixed(1)}L${(68 + x * 23).toFixed(1)} ${(22 + y * 23).toFixed(1)}`; }).join("");
    return `<path d="${rays}" stroke="var(--i-sun-1)" stroke-width="3" stroke-linecap="round"/><circle cx="68" cy="22" r="13" fill="${o.off ? "var(--wire)" : "url(#ar-sun)"}"/><path d="M14 90h56l14-6H28z" ${SHADE}/><path d="M34 70v19M64 70v19" stroke="var(--ar-steel2)" stroke-width="3.5"/>
      <path d="${quad(0, 1, 0, 1)}" fill="url(#ar-pv)" stroke="var(--ar-case2)" stroke-width="3" stroke-linejoin="round"/><path d="${cells}" stroke="#9fc0ee" stroke-opacity=".55"/><path d="M${at(0.08, 0.05)}L${at(0.42, 0.05)}L${at(0.12, 0.95)}L${at(0.04, 0.95)}z" fill="#fff" opacity=".13"/>`;
  },
  inv(o) {
    const lamp = o.bad ? "#ff5a4d" : o.off ? "#697381" : "#54e0a4";
    return `<rect x="23" y="8" width="58" height="80" rx="6" ${SHADE}/><rect x="19" y="4" width="58" height="78" rx="6" ${FRAME}/><path d="M19 56h58v20a6 6 0 0 1-6 6H25a6 6 0 0 1-6-6z" fill="url(#ar-dark)"/><path d="M71 5v51" stroke="var(--ar-edge)" stroke-opacity=".5"/><rect x="33" y="17" width="26" height="18" rx="2.5" fill="#12181f"/>
      <path d="${o.bad ? "M46 20.5v7.5M46 31.4v.1" : o.off ? "M37 26h18" : "M36.500 28l4-5 4 3 4-5 6.500 5"}" fill="none" stroke="${lamp}" stroke-width="${o.bad ? 3 : 1.7}" stroke-linejoin="round" stroke-linecap="round"/><g fill="${lamp}"><circle cx="40" cy="43" r="1.7"/><circle cx="46" cy="43" r="1.7"/></g><circle cx="52" cy="43" r="1.7" fill="var(--ar-edge)"/>
      ${[27, 36, 45, 54, 63].map((x) => `<rect x="${x}" y="82" width="6" height="7" rx="1.5" fill="url(#ar-dark)"/><path d="M${x} 85h6" stroke="#697381"/>`).join("")}<path d="M27 64h42M27 69h42" stroke="#59636f" stroke-width="1.5"/>`;
  },
  bat(o) {
    const k = Math.min(4, Math.max(1, o.n || 2)), mh = (70 - 3 * (k - 1)) / k, fill = o.soc == null ? 0 : (67 * Math.max(4, Math.min(100, o.soc))) / 100;
    const unit = (_, i) => { const y = 11 + i * (mh + 3), rows = Math.max(1, Math.min(4, Math.floor((mh - 13) / 5))); return `<rect x="39" y="${y.toFixed(1)}" width="33" height="${mh.toFixed(1)}" rx="3" fill="url(#ar-dark)"/><path d="${[...Array(rows)].map((_, r) => `M45 ${(y + 6 + r * 4).toFixed(1)}h21`).join("")}" stroke="#69737f" stroke-width="1.5"/><rect x="48" y="${(y + mh - 8).toFixed(1)}" width="13" height="3.6" rx="1.8" fill="#8a95a3"/><circle cx="67" cy="${(y + mh - 6).toFixed(1)}" r="1.5" fill="${o.soc == null ? "#697381" : "#54e0a4"}"/>`; };
    return `<rect x="21" y="8" width="62" height="84" rx="6" ${SHADE}/><path d="M24 88v4M72 88v4" stroke="var(--ar-steel2)" stroke-width="5"/><rect x="17" y="4" width="62" height="84" rx="6" ${FRAME}/><rect x="24" y="11" width="9" height="70" rx="4.5" fill="#1d232b"/>
      ${fill ? `<rect x="25.5" y="${(79.5 - fill).toFixed(1)}" width="6" height="${fill.toFixed(1)}" rx="${Math.min(3, fill / 2).toFixed(1)}" fill="url(#ar-${o.bad ? "alarm" : "green"})"/>` : ""}${[...Array(k)].map(unit).join("")}`;
  },
  grid(o) {
    const c = o.bad ? "var(--bad)" : o.off ? "var(--ar-off)" : "url(#ar-steel)", ends = [[20, 21], [76, 21], [11, 36], [85, 36], [23, 50], [73, 50]];
    return `<path d="M22 92h56l-8-4H30z" ${SHADE}/><g fill="none" stroke="${c}" stroke-linejoin="round" stroke-linecap="round"><path stroke-width="2.8" d="M32 90 43 40 45.500 5h5L53 40l11 50"/><path stroke-width="2.2" d="M45 14 20 21h56L51 14M44 28 11 36h74L52 28M43 43l-20 7h50l-20-7"/><path stroke-width="1.5" d="M45 14l7 7-8 7 9 8-10 7 12 9-15 11 19 13-23 14M51 14l-7 7 8 7-9 8 10 7-12 9 15 11-19 13 23 14M41 50h14M38 62h20M35 76h26"/></g>
      <path d="${ends.map(([x, y]) => `M${x} ${y}v8`).join("")}" stroke="var(--ar-steel2)" stroke-width="1.5"/><path d="${ends.map(([x, y]) => `M${x - 2.5} ${y + 3}h5M${x - 2.5} ${y + 6}h5`).join("")}" stroke="${o.bad ? c : "#a5563a"}" stroke-width="2"/>`;
  },
  eps(o) {
    return `<rect x="15" y="15" width="72" height="72" rx="10" ${SHADE}/><rect x="11" y="11" width="72" height="72" rx="10" ${FRAME}/><circle cx="47" cy="47" r="27" fill="url(#ar-dish)" stroke="var(--ar-edge)"/><circle cx="47" cy="47" r="21" fill="url(#ar-case)"/><g fill="#20262d"><circle cx="37.5" cy="47" r="3.8"/><circle cx="56.5" cy="47" r="3.8"/></g><path d="M47 23.500v5M47 65.500v5" stroke="#9a7b35" stroke-width="4"/>
      <path d="M76 58l14 5v10c0 8-6 13-14 16-8-3-14-8-14-16V63z" fill="${o.off ? "var(--ar-off)" : "url(#ar-green)"}" stroke="var(--card)" stroke-width="2.5"/><path d="M78 65l-7 10h5l-2 8 8-11h-5z" fill="#fff"/>`;
  },
  load(o) {
    const win = [[26, 48], [56, 48]].map(([x, y]) => `<rect x="${x}" y="${y}" width="15" height="14" rx="1.5" fill="${o.off ? "#75808f" : "#ffc94d"}" stroke="var(--ar-case1)" stroke-width="2"/><path d="M${x + 7.5} ${y}v14M${x} ${y + 7}h15" stroke="var(--ar-case1)" stroke-width="1.5"/>`).join("");
    return `<path d="M16 90h72l-6-5H22z" ${SHADE}/><path d="M64 14h9v20h-9z" fill="var(--ar-steel2)"/><path d="M18 42 48 17l30 25v46H18z" fill="url(#ar-case)"/><path d="M62 30l16 12v46H62z" ${SHADE}/><path d="M6 47 48 11l42 36-5 5.500L48 21 11 52.500z" fill="url(#ar-dark)"/>${win}<path d="M41 88V70a2 2 0 0 1 2-2h11a2 2 0 0 1 2 2v18z" fill="#8a5a3a"/><circle cx="52.5" cy="79" r="1.3" fill="#ffe2a0"/>`;
  }
};
const batArt = () => { const soc = V("soc"); return { soc: soc == null ? null : Math.round(soc), n: V("bat_count"), bad: soc != null && soc <= LOW_SOC }; };
const ART_DEFS = [["case", "var(--ar-case1)", "var(--ar-case2)"], ["dish", "var(--ar-case2)", "var(--ar-case1)"], ["dark", "#3d444e", "#1f242b"], ["pv", "#2d62ad", "#122a52"], ["sun", "#ffd968", "#f59a0b"], ["green", "#4ee0a2", "#0f9a60"], ["alarm", "#ff8a6b", "#d92d20"], ["steel", "var(--ar-steel1)", "var(--ar-steel2)"], ["ct", "#5b93f5", "#1c449c"]]
  .map(([k, a, b]) => `<linearGradient id="ar-${k}" x1="0" y1="0" x2="1" y2="1"><stop style="stop-color:${a}"/><stop offset="1" style="stop-color:${b}"/></linearGradient>`).join("");
document.querySelector("svg.defs > defs").insertAdjacentHTML("beforeend", ART_DEFS);
// where everything stands. A phone: the figures of EPS and GRID under them. A wide panel: beside them, and amperes at the CT
function places(W) {
  if (W >= 540) {
    const u = (W - 540) / 120, amps = W >= 600, t = 80 + 12 * u, R = W - 46 - 8 * u, v = R + 11, am = amps ? v - 60 - 6 * u : null, w = (amps ? am - 60 : v - 62), tx = w - 66, j = tx - 18;
    return { big: true, t, L: t / 2 + 4 + 6 * u, c: j - 160 - 26 * u, j, k: (tx + w + 17) / 2 + (amps ? 6 : 0), R, tx, w, am, v, e: 8, sw: 1.25, z: 1.25, row: 20, nm: 19, num: 43, y1: 4, g1: 38, g2: 20 };
  }
  const x = Math.max(0, W - 360), t = Math.min(64, 42 + (W - 298) * 0.34), R = W - 34, v = W - 14, w = v - 58 - x * 0.05, tx = w - 63, j = tx - 15 - x * 0.3;
  return { t, L: t / 2 + 2 + x * 0.08, c: j - 89 - x * 0.2, j, k: Math.min((tx + w + 17) / 2 + 2, R - t / 2 - 13), R, tx, w, am: null, v, e: 5.5, sw: 1, z: 0.95, row: 17.5, nm: 15, num: 34, y1: 2, g1: 28, g2: 15 };
}
function buildFlow() {
  const real = Math.min(660, Math.round($("#flow").clientWidth)); if (!real) return false;
  if (FG?.real === real) return true;
  const W = Math.max(298, real), p = places(W), { big, t, L, c, j, k: ctX, R, e, row, nm } = p, a = t / 2;
  const y1 = p.y1, y2 = y1 + t + p.g1, m = y2 + a, yb = y2 + t, y3 = yb + p.num + row * 3 + p.g2, H = big ? y3 + t + 32 : y3 + t + p.num + row * 3 + 6;
  const svg = s("svg", { class: "flow" + (big ? " big" : ""), viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": T("Потоки енергії"), style: `max-width:${W}px` });
  // a wire: its two ends, the first is where the energy above zero comes from; ph: three wires side by side, each with its own direction
  const wire = {}, cables = s("g"), lights = s("g"), tags = s("g"); svg.append(cables, lights);
  const run = (k, x1, ya, x2, yb2, o = {}) => {
    const down = x1 === x2, x = (wire[k] = { li: [], ends: [[x1, ya], [x2, yb2]], down, open: o.open || [0, 0] });
    for (const i of o.ph ? [0, 1, 2] : [null]) {
      const d = i == null ? 0 : (i - 1) * e, P = (n) => (down ? `${x1 - d} ${n ? yb2 : ya + (o.tap ? d : 0)}` : `${n ? x2 : x1} ${ya + d}`), li = { way: [`M${P(0)}L${P(1)}`, `M${P(1)}L${P(0)}`], g: s("g"), dot: s("path", { class: "dot" }) };
      li.g.append(s("path", { class: "fl" + (i == null ? " dc" : " f" + "RST"[i]), d: li.way[0] }), s("path", { class: "hi", d: li.way[0], transform: down ? "translate(-1,0)" : "translate(0,-1)" })); li.i = i; li.l = s("g"); li.l.append(li.dot);
      if (o.tap) { li.tap = s("circle", { class: "tap f" + "RST"[i], cx: x1 - d, cy: ya + d, r: big ? 3.6 : 2.8 }); }
      cables.append(li.g); lights.append(li.l); x.li.push(li);
    }
    x.tag = s("g", { class: "tag" }); x.tag.append(s("circle", { r: big ? 9.5 : 7.5 }), s("path", { d: big ? "M-2-4.500 2.500 0-2 4.500" : "M-1.500-3.500 2 0-1.500 3.500" })); x.back = big ? 9 : 7; tags.append(x.tag);
  };
  run("sun", c, y1 + t - t * 0.06, c, y2 + t * 0.03); run("bat", L + a * 0.72, m, c - a * 0.6, m);
  run("load", j, m, j, y3 + t * 0.1, { ph: 1, tap: 1 }); run("inv", j, m, c + a * 0.6, m, { ph: 1, open: [0, 1] }); run("grid", R - a * 0.62, m, j, m, { ph: 1, open: [1, 0] }); run("eps", c, yb - t * 0.08, c, y3 + t * 0.1, { ph: 1 });
  for (const l of wire.load.li) svg.append(l.tap);
  const node = {}, at = { sun: [c, y1], bat: [L, y2], inv: [c, y2], ct: [ctX, y2], grid: [R, y2], eps: [c, y3], load: [j, y3] };
  const txt = (g, x, y, cls, anchor, v = "") => { const el = s("text", { x: x.toFixed(1), y: y.toFixed(1), class: cls, "text-anchor": anchor }, v); g.append(el); return el; };
  const figure = (g, x, y, anchor) => { const num = txt(g, x, y, "num", anchor), v = s("tspan"), un = s("tspan", { class: "un", dx: 3 }); num.append(v, un); return { num, v, un }; };
  // figures that end on one line: x is where the number ends, the unit follows
  const cell = (g, x, y) => ({ v: txt(g, x, y, "rv", "end"), u: txt(g, x + 3.5, y, "ru", "start") });
  // the letter of a phase with a piece of its wire: the same colour as on the wires and the charts
  const letter = (g, x, y, i) => { g.append(s("path", { class: "ph-w f" + "RST"[i], d: `M${x + 1.5} ${y - 9}v8` })); txt(g, x + 6, y, "ph-l", "start", "RST"[i]); };
  for (const [k, name] of OBJ) {
    const [x, y] = at[k], n = (node[k] = { k: "", rows: [] }), side = big && (k === "eps" || k === "load"), g = (n.g = s("g", { class: "nd", id: "n-" + k, tabindex: 0, role: "button", "aria-haspopup": "dialog" }));
    let box;
    if (k === "sun") {
      const x0 = x + a + (big ? 16 : 10), y0 = y + (big ? 17 : 12), nmT = txt(g, x0, y0, "nm", "start", name); n.num = s("tspan", { class: "num", dx: 8 }); n.v = s("tspan"); n.un = s("tspan", { class: "un", dx: 3 }); n.num.append(n.v, n.un); nmT.append(n.num);
      n.rows = [0, 1, 2].map((i) => { const yy = y0 + (big ? 23 : 18) + i * row; txt(g, x0, yy, "nm", "start", "PV" + (i + 1)); return [cell(g, x0 + (big ? 80 : 72), yy), cell(g, x0 + (big ? 138 : 126), yy)]; });
      box = [x - a - 4, y - 2, a * 2 + (big ? 178 : 150), t + 4];
    } else if (side || k === "eps" || k === "load") {
      const x0 = side ? x + a + 12 : x - 38, ty = side ? y - 4 : y + t, base = ty + p.num - (side ? 4 : 0); txt(g, side ? x0 : x, ty + (side ? 17 : nm), "nm", side ? "start" : "middle", name); Object.assign(n, figure(g, side ? x0 : x, base, side ? "start" : "middle"));
      n.rows = [0, 1, 2].map((i) => { const yy = base + row * (i + 1); letter(g, x0, yy, i); return [cell(g, x0 + 59, yy)]; });
      box = side ? [x - a - 4, y - 6, t + 98, t + 14] : [x - 39, y - 2, 78, H - y + 2];
    } else if (k === "bat") {
      txt(g, x, yb + nm, "nm", "middle", name); Object.assign(n, figure(g, x, yb + p.num, "middle")); n.rows = [0, 1, 2].map((i) => txt(g, x, yb + p.num + row * (i + 1), "nm", "middle"));
      box = [Math.max(0, x - a - 6), y - 2, a * 2 + 10, t + p.num + row * 3 + 8];
    } else if (k === "inv") {
      const x0 = x + (big ? 18 : 12); txt(g, x0, yb + nm, "nm", "start", name); Object.assign(n, figure(g, x0, yb + p.num, "start")); box = [x - a, y - 2, a + (big ? 96 : 72), t + p.num + 8];
    } else {
      const left = k === "ct" && !big; txt(g, x, yb + nm, "nm", "middle", name); Object.assign(n, figure(g, left ? p.tx + 1 : x, yb + p.num, left ? "start" : "middle"));
      n.rows = [0, 1, 2].map((i) => { const yy = yb + p.num + row * (i + 1); if (k === "grid") return [cell(g, p.v, yy)]; letter(g, p.tx, yy, i); return [cell(g, p.w, yy), ...(p.am ? [cell(g, p.am, yy)] : [])]; });
      const from = k === "ct" ? p.tx - 3 : p.v - 32, to = k === "ct" ? p.v - 32 : W; box = [from, y - 2, to - from, t + p.num + row * 3 + 8];
    }
    if (k === "ct") {
      // the far half of the ring stands behind the wires, the near half in front of them, so the wires go through it
      const tr = `translate(${x.toFixed(1)},${m}) scale(${p.z})`, far = s("g", { transform: tr }); far.innerHTML = '<path d="M0-15A7 15 0 0 1 0 15" fill="none" stroke="#1b2a4a" stroke-width="8"/>'; svg.insertBefore(far, cables);
      n.pic = s("g", { transform: tr }); n.pic.innerHTML = '<path d="M0-15A7 15 0 0 0 0 15" fill="none" stroke="url(#ar-ct)" stroke-width="8"/><path d="M-3-12.500A6 13 0 0 0-3 12.500" fill="none" stroke="#a9c8ff" stroke-opacity=".7" stroke-width="1.3"/><rect x="-7" y="-23" width="14" height="9" rx="2.5" fill="url(#ar-ct)"/><rect x="-5" y="13" width="10" height="7" rx="2" fill="#1b2a4a"/>';
      g.append(s("path", { class: "lead", d: `M${x.toFixed(1)} ${m + 19 * p.z}V${yb + nm - 13}` }));
    } else n.pic = s("g", { transform: `translate(${x - a},${y}) scale(${t / 96})` });
    g.prepend(s("rect", { class: "hit", x: box[0], y: box[1], width: box[2], height: box[3], rx: 10 }), n.pic);
    // why GRID has no figures: no supply or no data. That GRID is worked out is said in its details
    if (k === "load") n.note = [0, 1].map((i) => txt(g, big ? x : x + 42, big ? y + t + 15 + i * 15 : y + a - 2 + i * 15, "nm note", big ? "middle" : "start"));
    g.addEventListener("click", () => openSheet(k)); svg.append(g);
  }
  svg.append(tags); FG = { real, W, p, wire, node, svg }; $("#flow").replaceChildren(svg); return true;
}
const put = (e, v) => { if (e.textContent !== v) e.textContent = v; };
const attr = (el, a, v) => { if (el.getAttribute(a) !== v) el.setAttribute(a, v); };
// figures of a node: per line [value, unit, class] for every column
function setRows(n, rows) { rows.forEach((l, i) => l.forEach(([v, u, c = ""], x) => { const q = n.rows[i][x]; if (!q) return; put(q.v, v); put(q.u, u); attr(q.v, "class", ("rv " + c).trim()); })); }
// more power, faster light; the pace changes in steps, so that it does not jump at every reading
const pace = (w) => (w < 700 ? 1.6 : w < 2500 ? 1.15 : w < 6000 ? 0.8 : 0.6) + "s";
// w: the whole power, above zero = from the first end to the second; by: the same per phase, a wire each, thicker with more power
function setWire(k, w, by) {
  const x = FG.wire[k], on = Math.abs(w) > 30, back = on && w < 0 ? 1 : 0;
  x.li.forEach((li) => {
    const v = by ? by[li.i] : w, go = Math.abs(v) > 30, way = li.way[go && v < 0 ? 1 : 0], size = by ? FG.p.sw * (go ? Math.min(5, 2.4 + Math.abs(v) / 1500) : 1.7) : FG.p.sw * 6.5;
    attr(li.g, "class", go ? "on" : ""); attr(li.l, "class", go ? "on" : ""); attr(li.g.firstChild, "stroke-width", size.toFixed(1)); attr(li.dot, "d", way); attr(li.dot, "stroke-width", Math.max(1.3, size * 0.42).toFixed(1));
    if (go && li.p !== pace(Math.abs(v))) li.dot.style.animationDuration = li.p = pace(Math.abs(v)); if (li.tap) attr(li.tap, "class", `tap f${"RST"[li.i]}${go ? " on" : ""}`);
  });
  const [ex, ey] = x.ends[1 - back], [sx, sy] = x.ends[back], len = Math.hypot(ex - sx, ey - sy), ux = (ex - sx) / len, uy = (ey - sy) / len, off = { sun: 0.1, bat: back ? 0.13 : 0.04, load: 0.12, inv: 0.05, grid: 0.13, eps: 0.22 }[k] * FG.p.t + x.back;
  attr(x.tag, "class", on && !x.open[back] ? "tag on" : "tag"); attr(x.tag, "transform", `translate(${(ex - ux * off).toFixed(1)},${(ey - uy * off).toFixed(1)}) rotate(${Math.round((Math.atan2(uy, ux) * 180) / Math.PI)})`);
  return on;
}
// Where the energy really goes. EPS hangs on the inverter, GRID on the branch between the inverter and the grid, so what flows between
// the inverter and the branch is the balance there: what comes from the grid less what GRID takes. Above zero it goes to the inverter
// (EPS, the charge), below zero it comes from it (the battery or the sun feeds GRID or is given to the grid).
function flowOf(n) {
  const ld = PH.map((p) => { const w = phaseLoad(p), e = Math.min(w, V("eps_w_" + p) || 0); return [e, w - e]; }), E = ld.reduce((a, x) => a + x[0], 0), G = n.off ? 0 : ld.reduce((a, x) => a + x[1], 0);
  const net = n.off ? 0 : loadStale() ? NaN : n.imp - n.exp;
  return { ld, E, G, H: E + G, net, toInv: n.off ? 0 : net - G, bat: n.dis - n.chg };
}
// what feeds a load now, in words
function fedBy(n, k) {
  const F = flowOf(n), own = [n.pv > 30 ? T("сонце") : "", F.bat > 30 ? T("батарея") : ""], grid = F.net > 30, l = k === "load" ? [grid ? T("мережа") : "", ...(F.toInv < -30 ? own : [])] : [...own, grid && F.toInv > 30 ? T("мережа") : ""];
  return l.filter(Boolean).join(T(" і ")) || "—";
}
// what the CT on the grid input reads on a phase: above zero it is drawn from the grid, below zero given to it
const ctW = (p) => { const i = V("import_w_" + p), e = V("export_w_" + p); return i == null && e == null ? null : (i || 0) - (e || 0); };
function renderFlow(n) {
  if (!buildFlow()) return;
  n.epsOk = sum("eps_w_r", "eps_w_s", "eps_w_t") != null; const F = flowOf(n), N = FG.node, none = V("soc") == null && !n.ph.some((p) => p.v != null), soc = V("soc"), low1 = soc != null && soc <= n.resFloor + 5, fault = (STATE.alarms || []).some((a) => codeInfo(a).severity === "fault"), lim = LIM();
  const pic = (k, o) => { const key = JSON.stringify(o); if (N[k].k !== key) { N[k].k = key; N[k].pic.innerHTML = ART[k](o); } };
  const num = (k, w, txt, cls) => { if (none) [txt, cls] = ["—", "off"]; const [a, b = ""] = txt ? (/ (°C|%|\S*[ГH]\S+)$/.test(txt) ? txt.split(" ") : [txt]) : pw(w).split(/ (?=\D+$)/); put(N[k].v, a); put(N[k].un, b); attr(N[k].num, "class", `num ${cls || (Math.abs(w) > 30 || txt ? "" : "off")}${a.length > 8 ? " long" : ""}`); if (k === "grid") attr(N[k].num, "x", (FG.p.R - (a.length > 8 && !FG.p.big ? 10 : 0)).toFixed(1)); };
  // one phase or string: watts, from ten thousand in kilowatts, so that the line keeps its width
  const cell = (w) => (w == null || Number.isNaN(w) ? ["—", T("Вт")] : [(w < 0 ? "−" : "") + (Math.abs(w) >= 9999.5 ? nf(Math.abs(w) / 1000, 1) : nf(Math.abs(w))), Math.abs(w) >= 9999.5 ? T("кВт") : T("Вт")]);
  pic("sun", { off: !(n.pv > 30) }); num("sun", n.pv, sum("pv1_w", "pv2_w", "pv3_w") == null ? "—" : ""); setRows(N.sun, [1, 2, 3].map((i) => [cell(V(`pv${i}_w`)), [nf(V(`pv${i}_v`)), T("В")]]));
  const noBat = V("bat_charge_w") == null && V("bat_discharge_w") == null;
  pic("bat", batArt()); num("bat", 0, soc == null ? "—" : `${nf(soc)} %`, low1 ? "bad" : "");
  [noBat ? "—" : Math.abs(F.bat) <= 30 ? T("у спокої") : F.bat > 0 ? T("віддає") : T("заряд"), noBat ? "—" : pw(Math.abs(F.bat)), V("bat_v") == null ? "—" : T`${nf(V("bat_v"), 1)} В`].forEach((x, i) => put(N.bat.rows[i], x));
  pic("inv", { off: none, bad: fault }); const tr = Math.max(V("t_radiator1") ?? -99, V("t_radiator2") ?? -99); num("inv", 0, fault ? T("аварія") : tr > -99 ? `${nf(tr)} °C` : "—", fault ? "bad" : "");
  const vs = n.ph.filter((p) => p.v != null), up = vs.filter((p) => p.v >= lim.dead), gone = vs.length - up.length, dead = vs.length > 0 && !up.length, hz = V("grid_hz");
  pic("grid", { bad: gone > 0, off: none || n.off }); num("grid", 0, dead ? T("немає") : n.off ? T("відключена") : hz > 40 ? `${nf(hz, 1)} ${T("Гц")}` : "—", dead ? "bad" : n.off ? "warn" : ""); setRows(N.grid, n.ph.map((p) => [[nf(p.v), T("В"), vCls(p.v)]]));
  // while the inverter is off a grid that has voltage, it does not read the CT, and nobody knows what GRID takes
  const blind = n.off && !dead, net = PH.map(ctW), side = F.ld.map((x) => (n.off ? 0 : x[1])), brk = STATE.breaker_a;
  num("ct", F.net, blind || Number.isNaN(F.net) || net.every((w) => w == null) ? "—" : F.net < -30 ? `−${pw(-F.net)}` : ""); setRows(N.ct, PH.map((p, i) => { const w = none || blind ? null : dead ? 0 : net[i], a = w == null ? null : dead ? 0 : gridAmps(p), c = brk && a >= brk * 0.9 ? (a > brk ? "bad" : "warn") : ""; return [cell(w), [nf(a, 1), T("А"), c]]; }));
  pic("eps", { off: !(F.E > 30) }); num("eps", F.E, n.epsOk ? "" : "—"); setRows(N.eps, PH.map((p) => [cell(V("eps_w_" + p))]));
  pic("load", { off: !(F.G > 30) }); num("load", F.G, blind ? "—" : ""); setRows(N.load, F.ld.map((x, i) => [cell(none || blind || V("import_w_" + PH[i]) == null ? null : dead ? 0 : x[1])]));
  (none ? ["", ""] : dead ? [T("без"), T("живлення")] : blind ? [T("немає|data"), T("даних")] : ["", ""]).forEach((x, i) => put(N.load.note[i], x)); homeLine(n);
  const thru = net.map((w) => (n.off ? 0 : w ?? 0));
  setWire("sun", n.pv); setWire("bat", F.bat); setWire("eps", F.E, F.ld.map((x) => x[0])); setWire("grid", F.net, thru); setWire("inv", F.toInv, thru.map((w, i) => w - side[i])); setWire("load", F.G, side);
  const say = { sun: T`Сонце: ${pw(n.pv)}`, bat: T`Батарея: ${nf(soc)} %, ${Math.abs(F.bat) <= 30 ? T("відпочиває") : (F.bat > 0 ? T("віддає ") : T("заряджається ")) + pw(Math.abs(F.bat))}`, inv: T`Інвертор: ${fault ? T("аварія") : modeTxt() || "—"}`,
    ct: T`CT на вводі: ${blind || Number.isNaN(F.net) ? T("немає даних") : (F.net < -30 ? T("віддається ") : T("береться ")) + pw(Math.abs(F.net))}`, grid: T`Мережа: ${dead ? T("немає") : n.off ? T("інвертор відключився") : hz > 40 ? `${nf(hz, 2)} ${T("Гц")}` : "—"}`, eps: T`EPS, з резервом: ${pw(F.E)}`, load: T`GRID, без резерву: ${dead ? T("без живлення") : blind ? T("немає даних") : pw(F.G)}` };
  for (const k in say) attr(N[k].g, "aria-label", say[k] + T(". Докладно"));
}

// what the house takes, one line under the title; it opens the details of the whole house
function homeLine(n = STATE && now()) {
  if (!n) return;
  const F = flowOf(n), live = conn() === "live", dead = n.ph.every((p) => p.v != null && p.v < LIM().dead), none = V("eps_w_r") == null && V("load_w") == null;
  setText("#homeSum", none ? T("Споживання дому: —") : nb(`${live ? "" : T`Останні дані о ${STATE.t ? hm(STATE.t) : "—"}: `}${n.off && !dead ? `${live ? T("EPS споживає") : T("EPS споживав")} ${pw(F.E)}` : `${live || STATE.t == null ? T("Дім споживає") : T("дім споживав")} ${pw(F.H)}`}`));
}
$("#homeSum").addEventListener("click", () => openSheet("home"));

// ---------- the details of an object: a sheet over the page, "back" closes it ----------
let SHEET = null;
const go = (hash, l, preset) => h("a", { class: "go-l", href: "#" + hash, "data-preset": preset || null }, l);
const kvRow = (l, v, sub) => h("div", {}, h("dt", {}, l), h("dd", {}, nb(v ?? "—"), sub ? h("small", {}, nb(sub)) : null));
const un = (k, u, d = 0) => (V(k) == null ? "—" : `${nf(V(k), d)} ${u}`);
const CALC = T("* розрахунок: інвертор і мережа разом мінус EPS. Окремого лічильника GRID немає.");
const SHEETS = {
  sun: (n) => { const st = [1, 2, 3].filter((i) => V(`pv${i}_v`) != null || V(`pv${i}_w`) != null), d = todayE();
    return [h("table", { class: "ph" }, h("thead", {}, h("tr", {}, h("th"), ...st.map((i) => h("td", {}, h("b", {}, `PV${i}`))))), h("tbody", {}, phRow(T("Потужність, Вт"), st.map((i) => nf(V(`pv${i}_w`))), "vv"), phRow(T("Напруга, В"), st.map((i) => nf(V(`pv${i}_v`)))))),
      h("dl", { class: "kv" }, kvRow(T("Разом"), pw(n.pv)), kvRow(T("Сьогодні"), T`${nf(d.pv, 1)} кВт·год`))]; },
  bat: (n) => { const F = flowOf(n), a = V("bat_a"), ban = [V("i90_b7_bms_status_5_bit7_charge_allowed") === false ? T("заряд") : "", V("i90_b6_bms_status_5_bit6_discharge_allowed") === false ? T("розряд") : ""].filter(Boolean), [l, b, e] = runway(n);
    return [h("dl", { class: "kv" }, kvRow(T("Заряд"), un("soc", "%")), kvRow(T("Зараз"), Math.abs(F.bat) <= 30 ? T("відпочиває") : `${F.bat > 0 ? T("віддає") : T("заряджається")} ${pw(Math.abs(F.bat))}`), kvRow(T("Напруга"), un("bat_v", T("В"), 1)), kvRow(T("Струм"), a == null ? "—" : T`${nf(Math.abs(a), 1)} А`, Math.abs(a ?? 0) > 0.5 ? (a < 0 ? T("розряд") : T("заряд")) : null),
      kvRow(l, b, e), n.off || l === outage(n)[0] ? null : kvRow(...outage(n)), kvRow(T("Межа струму заряду"), un("bms_max_chg_a", T("А"))), kvRow(T("Межа струму розряду"), un("bms_max_dischg_a", T("А"))), ban.length ? kvRow(T("BMS заборонила"), ban.join(T(" і "))) : null, kvRow(T("Комірки"), V("cell_t_max") == null ? "—" : `${nf(V("cell_t_min"))}–${nf(V("cell_t_max"))} °C`))]; },
  inv: () => { const al = (STATE.alarms || []).map(codeInfo);
    return [h("dl", { class: "kv" }, kvRow(T("Режим"), modeTxt() || "—"), ...al.map((c) => kvRow(c.severity === "fault" ? T("Аварія") : c.severity === "grid" ? T("Мережа") : T("Попередження"), c.code, c.title)), kvRow(T("Радіатор 1"), un("t_radiator1", "°C")), kvRow(T("Радіатор 2"), un("t_radiator2", "°C")), kvRow(T("Напруга шини"), un("bus1_v", T("В"))), kvRow(T("Частота EPS"), un("eps_hz", T("Гц"), 2)))]; },
  ct: (n) => { const blind = n.off && n.live > 0, net = PH.map((p) => (blind ? null : n.off ? 0 : loadStale() ? null : ctW(p))), brk = STATE.breaker_a, F = flowOf(n), back = net.some((w) => w < 0);
    return [phTable([phRow(back ? T("Потужність, Вт*") : T("Потужність, Вт"), net.map((w) => (w < 0 ? "−" : "") + nf(w == null ? null : Math.abs(w))), "vv"), phRow(T("Струм, А"), PH.map((p, i) => { const a = net[i] == null ? null : gridAmps(p); return a == null ? "—" : [nf(a, 1), brk && a >= brk * 0.9 ? (a > brk ? "bad" : "warn") : ""]; }))]),
      back ? h("p", { class: "hint" }, T("* мінус — віддається в мережу")) : null,
      h("dl", { class: "kv" }, kvRow(T("Разом"), blind ? T("немає даних") : n.off ? T("мережі немає") : pw(Math.abs(F.net)), n.off || !(Math.abs(F.net) > 30) ? null : F.net < -30 ? T("віддається") : T("береться")), kvRow(T("Автомат на вводі"), brk ? T`${nf(brk)} А` : T("не вказано"))),
      h("p", { class: "hint" }, T("CT — трансформатори струму на вводі. Вони міряють усе, що дім бере з мережі або віддає в неї. Струм розраховано з потужності й напруги, справжній може бути трохи більшим."))]; },
  grid: (n) => { const lim = LIM();
    return [phTable([phRow(T("Напруга, В"), PH.map((p) => voltCell(V("grid_v_" + p))), "vv"), phRow(T("Мінімум за добу"), PH.map((p, i) => minCell(minV?.[i])))]),
      h("dl", { class: "kv" }, n.off ? kvRow(T("Зараз"), n.live ? T("інвертор відключився") : T("мережі немає")) : null, kvRow(T("Частота"), V("grid_hz") > 40 ? un("grid_hz", T("Гц"), 2) : "—"), kvRow(T("Межі підключення"), T`${nf(lim.low)}–${nf(lim.high)} В`))]; },
  home: (n) => { const { ld } = flowOf(n), row = (l, f, c) => phRow(l, ld.map((x) => nf(Math.round(f(x)))), c), F = flowOf(n);
    return [phTable([row(T("Дім разом, Вт"), (x) => (n.off ? x[0] : x[0] + x[1]), "vv"), row(T("EPS, Вт"), (x) => x[0]), n.off ? phRow("GRID", ["—", "—", "—"]) : row(T("GRID, Вт*"), (x) => x[1])]), n.off ? null : h("p", { class: "hint" }, CALC),
      h("dl", { class: "kv" }, kvRow(T("Разом"), pw(F.H)), kvRow("EPS", pw(F.E), T("працює і без мережі")), kvRow("GRID", n.off ? (n.live ? T("немає даних") : T("без живлення")) : pw(F.G), n.off ? (n.live ? T("інвертор відключився від мережі") : T("немає мережі")) : T("лише коли є мережа")))]; },
  eps: (n) => { const F = flowOf(n), v = PH.map((p) => V("eps_v_" + p));
    return [phTable([phRow(T("Потужність, Вт"), F.ld.map((x) => nf(Math.round(x[0]))), "vv"), v.some((x) => x > 0) ? phRow(T("Напруга, В"), v.map((x) => nf(x))) : null].filter(Boolean)),
      h("dl", { class: "kv" }, kvRow(T("Разом"), pw(F.E)), kvRow(T("Зараз живить"), fedBy(n, "eps"))),
      h("p", { class: "hint" }, T("Резервний вихід інвертора. Коли зникає мережа, усе на ньому працює далі, від батареї та сонця."))]; },
  load: (n) => { const F = flowOf(n), dead = PH.map((p) => { const v = V("grid_v_" + p); return v != null && v < LIM().dead; }), all = dead.every(Boolean);
    return [phTable([phRow(n.off ? T("Потужність, Вт") : T("Потужність, Вт*"), F.ld.map((x, i) => (dead[i] ? [T("немає"), "bad"] : n.off ? "—" : nf(Math.round(x[1])))), "vv"), phRow(T("Напруга, В"), PH.map((p) => voltCell(V("grid_v_" + p))))]), n.off ? null : h("p", { class: "hint" }, CALC),
      h("dl", { class: "kv" }, kvRow(T("Разом"), all ? T("без живлення") : n.off ? T("немає даних") : pw(F.G)), n.off ? null : kvRow(T("Зараз живить"), fedBy(n, "load"))),
      h("p", { class: "hint" }, T("Навантаження без резерву. Коли зникає мережа або її фаза, воно вимикається; працює далі лише те, що на EPS."))]; } };
const SHEET_GO = { sun: () => [go("energy", T("Енергія за тиждень"))], bat: () => [go("battery", T("Батарея докладно"))], inv: () => [...(STATE.alarms?.length ? [go("alarms", T("Аварії і що робити"))] : []), go("device", T("Прилад докладно"))], ct: () => [go("grid", T("Струм по фазах за добу")), go("outages", T("Фази докладно"))], grid: () => [go("outages", T("Відключення за тиждень")), go("charts", T("Графік напруги"), "Фази мережі")],
  home: () => [go("charts", T("Графік дому по фазах"), "Навантаження по фазах"), go("charts", T("Графік EPS по фазах"), "Резерв по фазах")],
  eps: () => [go("charts", T("Графік EPS по фазах"), "Резерв по фазах")], load: () => [go("charts", T("Графік дому по фазах"), "Навантаження по фазах")] };
function drawSheet(k) {
  const box = $("#sheet");
  box.replaceChildren(h("div", { class: "sec-h" }, h("h2", { id: "shT" }, k === "home" ? T("Дім разом") : k === "ct" ? T("CT на вводі") : OBJ.find((x) => x[0] === k)[1]), h("time", { class: "muted", id: "shTm" }), h("button", { type: "button", class: "x", "aria-label": T("Закрити"), onclick: closeSheet, html: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>' })), h("div", { id: "shB" }), h("nav", { "aria-label": T("Куди далі") }, ...SHEET_GO[k]()));
}
// only the figures are renewed while it is open
function renderSheet() { if (!SHEET || !STATE) return; const c = conn(); setText("#shTm", (c === "live" ? "" : T("застаріло, ")) + (STATE.t ? hm(STATE.t) : "")); $("#shTm").className = c === "live" ? "muted" : "warn-t"; $("#shB").replaceChildren(...SHEETS[SHEET](now()).filter(Boolean)); }
function openSheet(k, push = true) {
  if (!STATE || document.body.classList.contains("offline") && !document.body.classList.contains("peek")) return;
  SHEET = k; drawSheet(k); renderSheet(); if (push) history.pushState({ sheet: k }, ""); const d = $("#sheet"); if (!d.open) d.showModal();
}
let sheetGo = null;
function closeSheet() { if (history.state?.sheet) history.back(); else shutSheet(); }
function shutSheet() { const k = SHEET; SHEET = null; if ($("#sheet").open) $("#sheet").close(); if (k) (k === "home" ? $("#homeSum") : FG?.node[k].g)?.focus({ preventScroll: true }); }
if (history.state?.sheet) history.replaceState(null, "");
addEventListener("popstate", () => { const k = history.state?.sheet; if (k && VIEW === "now") openSheet(k, false); else if (SHEET) shutSheet(); if (sheetGo) { const f = sheetGo; sheetGo = null; f(); } });
$("#sheet").addEventListener("cancel", (e) => { e.preventDefault(); closeSheet(); });
$("#sheet").addEventListener("click", (e) => {
  if (e.target === $("#sheet")) { const r = e.target.getBoundingClientRect(); if (e.clientY < r.top || e.clientX < r.left || e.clientX > r.right || e.clientY > r.bottom) closeSheet(); return; }
  const a = e.target.closest("a.go-l"); if (!a) return; e.preventDefault();
  // first the sheet leaves the history, then the page changes: "back" from there returns to the scheme
  sheetGo = () => { if (a.dataset.preset) usePreset(a.dataset.preset); goTo(a.hash.slice(1)); }; closeSheet(); if (!history.state?.sheet && sheetGo && !SHEET) { const f = sheetGo; sheetGo = null; f(); }
});

// ---------- now ----------
// how long the battery lasts (or how long until full): label, big value, detail
function runwayOf(n) {
  const [rl, rb, re] = runway(n), main = [h("span", {}, rl), h("b", {}, nb(rb)), h("em", {}, nb(re))];
  if (n.off || (n.chgEta == null && !(n.eta && n.dis >= n.imp))) return main;     // the big figure already answers the outage question
  const [l, v, sub] = outage(n);
  return [...main, h("p", { class: "also" }, nb(`${l}: ${v}`), h("small", {}, nb(sub)))];
}
// How long the battery lasts without the grid: always answered, whatever the battery is doing now. [label, value, detail]
function outage(n) {
  if (n.off) return n.eta ? [T("Без мережі вистачить на"), `~${dur(n.eta)}`, T`до ${n.floor} % (о ${at(n.eta)})`]
    : [T("У запасі без мережі"), T`${nf(n.kwh, 1)} кВт·год`, T`до межі ${n.floor} %, зараз батарея не розряджається`];
  if (n.kwhRes <= 0) return [T("Якщо зникне мережа"), T("запасу немає"), T`батарея на межі ${n.resFloor} %`];
  return n.outEta ? [T("Без мережі вистачить на"), `~${dur(n.outEta)}`, T`до ${n.resFloor} % при ${pw(n.avgEps)} на EPS (середнє за 5 хв), без сонця`]
    : [T("У запасі без мережі"), T`${nf(n.kwhRes, 1)} кВт·год`, T`до межі ${n.resFloor} %, на EPS майже нічого не ввімкнено`];
}
// Whether the battery will be charged from the grid when the night window ends, by the inverter's own settings.
const minutes = (t) => { const m = /^(\d{1,2}):(\d\d)$/.exec(t || ""); return m ? m[1] * 60 + +m[2] : null; };
function night(n) {
  const from = S("h68_ac_charge_window_1_start"), to = S("h69_ac_charge_window_1_end"), a = minutes(from), b = minutes(to), now = STATE.inverter_min;
  if (a == null || b == null || a === b || now == null) return null;
  const label = T`Заряд з мережі до ${to}`, soc = V("soc"), target = S("ac_chg_stop_soc");
  const bank = ((V("bat_capacity_ah") ?? 0) * (V("bat_v") ?? 51.2)) / 1000, set = Math.min(S("ac_chg_power_kw") ?? 0, ((V("bms_max_chg_a") ?? 1e6) * (V("bat_v") ?? 51.2)) / 1000);
  if (!S("h21_b7_ac_charge_enable")) return [label, T("вимкнено"), T("інвертор не заряджає батарею з мережі")];
  // type 0 sets no condition of its own: the inverter charges in its window all the same (seen on a TriP2 night after night)
  const type = S("h120_b1_ac_charge_type");
  if (type === 2) return [T("Заряд з мережі"), T("за напругою"), T`почнеться, коли батарея нижче ${nf(S("h158_ac_charge_start_voltage"), 1)} В`];
  if (type === 3) return [T("Заряд з мережі"), T("за зарядом"), T`почнеться, коли заряд нижче ${S("ac_chg_start_soc") ?? "—"} %, і йтиме до ${target ?? "—"} %`];
  if (soc == null || target == null || !bank || !set) return null;
  const inside = (now - a + 1440) % 1440 < (b - a + 1440) % 1440, hours = ((b - (inside ? now : a) + 1440) % 1440) / 60;
  if (inside && soc >= target) return [label, T("вже заряджена"), T`ціль ${target} %`];
  if (inside && n.off) return [label, T("мережі немає"), T("заряд почнеться, коли мережа з'явиться")];
  // inside the window: from the charge now and the power seen; before it: from the lowest charge the evening can leave
  const low = inside ? soc : Math.min(soc, S("eod_soc") ?? 10), seen = inside && n.gridChg ? avg5("night", n.chg, 200) / 1000 : 0, kw = seen || set * 0.95;
  const need = (bank * Math.max(0, target - low)) / 100 / kw;
  if (need <= hours) return inside ? [label, T`буде ${target} %`, T`приблизно о ${clockAt(now + need * 60)}`]
    : [label, T`встигне ${target} %`, need > 0 ? T`приблизно ${from}–${clockAt(a + need * 60)}, від ${low} %` : T("заряджати не доведеться")];
  const reach = Math.floor(low + (kw * hours * 100) / bank);
  return [label, T`лише ≈ ${reach} %`, inside ? T`ціль ${target} % за ${dur(hours)} не набереться` : T`з ${low} % ціль ${target} % за ${dur(hours)} не набереться`];
}
const clockAt = (min) => { const m = Math.round(min) % 1440; return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`; };
function renderBackup(n) {
  const rows = V("soc") == null || !V("bat_capacity_ah") ? [] : [outage(n), night(n)].filter(Boolean), box = $("#backup"), key = JSON.stringify(rows);
  if (box.dataset.k === key) return; box.dataset.k = key; $("#reserve").hidden = !rows.length;
  box.replaceChildren(...rows.map(([l, v, sub]) => h("div", {}, h("dt", {}, nb(l)), h("dd", {}, nb(v)), h("small", {}, nb(sub)))));
}
function runway(n) {
  return n.chgEta != null ? [T("До повної"), dur(n.chgEta), T`до ${n.target} %, приблизно о ${at(n.chgEta)}`]
    : n.eta && (n.off || n.dis >= n.imp) ? [T("Вистачить на"), dur(n.eta), T`до ${n.floor} % при ${pw(n.avgDis)}, приблизно о ${at(n.eta)}`]
    // idle on the grid: what matters is how long the backup output would last in an outage
    : n.outEta ? [T("Якщо зникне мережа, вистачить на"), `~${dur(n.outEta)}`, T`до ${n.resFloor} %, на резервному виході зараз ${pw(n.avgEps)}`]
    : [T("У запасі"), T`${nf(n.kwhRes, 1)} кВт·год`, T`до межі ${n.resFloor} %`];
}
let alertsKey = "";
function renderNow() {
  const n = now();
  const [title, sub] = finding(n);
  setText("#finding", title); setText("#findingSub", nb(sub)); setText("#flowT", STATE.t ? hm(STATE.t) : "");
  const swc = switchWarn(), cur = currentWarn();
  const toErrors = (el) => { el.classList.add("compact"); return clickable(el, () => show("alarms")); };
  // rebuilt only when an alarm changes: a tap must not lose its target to a refresh
  const alKey = JSON.stringify([swc, cur, STATE.alarms, Object.keys(CODES).length]);
  if (alKey !== alertsKey) { alertsKey = alKey; $("#alerts").replaceChildren(...(cur ? [clickable(Object.assign(alarmCard(cur), { className: `alarm compact${cur.severity === "fault" ? " bad" : ""}` }), () => goTo("grid"))] : []), ...(swc ? [toErrors(Object.assign(alarmCard({ ...swc, title: T`Перемикань за годину: ${STATE.switches.hour}` }), { className: "alarm warn-sw" }))] : []),
    ...(STATE.alarms || []).map((a) => toErrors(alarmCard(codeInfo(a))))); }
  renderFlow(n); renderBackup(n); renderSheet();
  renderToday(); loadForecast();
  renderPhases(n);
  if (JUMP) toBlock(JUMP);                              // opened by a link to a block: now the page above it has its real height
}
const todayE = () => ({ pv: sum("e_pv1_day", "e_pv2_day", "e_pv3_day"), imp: V("e_import_day"), load: V("e_load_day"), chg: V("e_chg_day"), dis: V("e_dischg_day"), exp: V("e_export_day") });

// the day's energy; what the battery took and gave, and what was drawn and given back, stand together with their signs
const ico = (k, o) => { const e = h("span", { html: gi(k, o) }); return e.firstChild; };
const DAY_ART = { sun: ["sun", "4 0 92 94"], grid: ["grid", "7 2 82 92"], home: ["load", "4 7 88 86"], battery: ["bat", "12 0 76 96"] };
const dayPic = (k, o) => { const [art, view] = DAY_ART[k]; return h("span", { class: "d-pic", html: `<svg viewBox="${view}" aria-hidden="true">${ART[art](o)}</svg>` }); };
function renderToday() {
  const d = todayE(), bat = batArt(), box = $("#today"), key = JSON.stringify([d, bat]); if (box.dataset.k === key) return; box.dataset.k = key;
  const one = (k, l, ...v) => h("div", {}, dayPic(k, k === "battery" ? bat : {}), h("dt", {}, l), h("dd", {}, ...v.map((x) => h("span", {}, x)))), f = (v) => nf(v, 1), back = d.exp >= 0.5;
  box.replaceChildren(one("sun", T("Сонце дало"), f(d.pv)), one("grid", back ? T("Взято і віддано") : T("Взято з мережі"), ...(back ? [`+${f(d.imp)}`, `−${f(d.exp)}`] : [f(d.imp)])), one("home", T("Спожив дім"), f(d.load)), one("battery", T("Заряд і розряд"), `+${f(d.chg)}`, `−${f(d.dis)}`));
}

// ---------- what the sun will still give ----------
let FC = null, FC_T = 0;
async function loadForecast() {
  if (Date.now() - FC_T < 600000 || document.hidden) return;
  FC_T = Date.now();
  try { FC = await api("/api/forecast"); } catch { FC_T -= 540000; return; }        // again in a minute; the last numbers stay
  renderForecast();
}
function renderForecast() {
  const box = $("#sunNext"), f = FC?.sun, was = box.hidden; box.hidden = !f;
  if (was !== box.hidden) pwPlot.redraw();      // the forecast stands beside the power chart: its height changes
  if (!f) return;
  const head = h("div", { class: "sec-h" }, h("h2", { id: "fcH" }, T("Прогноз сонця")), h("span", { class: "muted" }, T("кВт·год")));
  if (f.left == null) return box.replaceChildren(head, h("p", { class: "sub-l" }, T`Поки немає: ${f.note}.`));
  const at = (t) => Math.floor((((t + f.offset) % 86400) + 86400) % 86400 / 3600), all = [...f.today_h, ...f.tomorrow_h];
  const light = all.filter(([, w, got]) => w > 20 || got > 20).map(([t]) => at(t)), a = Math.min(...light, 11), b = Math.max(...light, 13), top = Math.max(500, ...all.map(([, w, got]) => got ?? w));
  // measured hours are solid, the ones ahead are pale; both days have the same scale
  const bars = (l) => [h("div", { class: "fc-b", "aria-hidden": "true" }, ...l.filter(([t]) => at(t) >= a && at(t) <= b).map(([t, w, got]) => h("i", { class: got == null ? "next" : null, style: `height:${((got ?? w) / top * 100).toFixed(1)}%`, title: `${at(t)}:00, ${got == null ? T("прогноз") : T("було")} ${pw(got ?? w)}` }))),
    h("div", { class: "fc-x", "aria-hidden": "true" }, ...[a, Math.round((a + b + 1) / 2), b + 1].map((x) => h("span", {}, `${x}:00`)))];
  const day = (l, v, sub, list) => h("div", {}, h("span", {}, l), h("b", {}, v), h("small", {}, nb(sub)), ...bars(list));
  // the whole day, not only the rest of it: the rest gets smaller with every hour, however good the forecast is
  const pv = todayE().pv, n = FC.night, said = f.promised;
  const today = pv == null ? day(T("Сьогодні ще"), nf(f.left, 1), "", f.today_h)
    : day(T("Сьогодні за день"), nf(pv + f.left, 1), said == null ? T`уже дало ${nf(pv, 1)}` : T`уже дало ${nf(pv, 1)}, учора обіцяв ${nf(said, 1)}`, f.today_h);
  box.replaceChildren(...[head, h("div", { class: "fc-d" }, today, day(T("Завтра"), nf(f.tomorrow, 1), f.range ? T`імовірно ${nf(f.range[0], 1)}–${nf(f.range[1], 1)}` : "", f.tomorrow_h)),
    f.note ? h("p", { class: "sub-l" }, T`Увага: ${f.note}.`) : null,
    n ? h("a", { class: "go-l", href: "#control" }, h("span", {}, FC.mode === "auto" ? T("Уночі зарядиться до ") : T("Порада: уночі заряджати до "), h("b", {}, nb(`${n.target} %`)))) : null].filter(Boolean));
}

// ---------- load per phase ----------
// The house on one phase = what the inverter puts out on it + what comes from the grid − what goes to the grid − what
// the inverter takes from the grid to charge. The three add up to load_w. eps_w_x is the part on the backup (EPS) output.
const PL_PLUS = (p) => ["inv_w_" + p, "import_w_" + p], PL_MINUS = (p) => ["export_w_" + p, "rect_w_" + p];
// Without grid inv/import/export all read 0 and the house lives on the backup output alone, so the load is never less than eps_w_x.
const PL_KEYS = ["r", "s", "t"].flatMap((p) => [...PL_PLUS(p), ...PL_MINUS(p), "eps_w_" + p]);
// a block of registers stopped answering and its values are gone: a sum without them would be a wrong number, so it is shown as "—"
const loadStale = () => (STATE?.stale_blocks || []).some((b) => b[0] === "I") && PL_KEYS.some((k) => V(k) == null);
const phaseLoad = (p) => loadStale() ? NaN : Math.max(0, V("eps_w_" + p) || 0, PL_PLUS(p).reduce((a, k) => a + (V(k) || 0), 0) - PL_MINUS(p).reduce((a, k) => a + (V(k) || 0), 0));
// everything the phase carries: the house plus what charges the battery (= from the grid + from the inverter - to the grid)
const phaseTotal = (p) => phaseLoad(p) + (V("rect_w_" + p) || 0);
const phaseV = (p) => (V("eps_v_" + p) > 50 ? V("eps_v_" + p) : V("grid_v_" + p));
// a table of figures: columns = phases (or battery modules, days), one row per quantity
const mxRow = (label, cells, cls) => h("tr", { class: cls || null }, h("th", { scope: "row" }, label), ...cells);
const mxTable = (heads, rows) => h("table", { class: "mx" }, h("thead", {}, h("tr", {}, h("td"), ...heads.map((x) => h("th", { scope: "col" }, x)))), h("tbody", {}, ...rows));
// "Історія → Мережа": the full table; the start page shows only its essence
function renderGridPage() {
  const n = now(), lim = LIM(), P = PH, brk = STATE.breaker_a;
  const w = P.map(phaseLoad), all = P.map(phaseTotal), tot = all.reduce((a, b) => a + b, 0);
  const g = (k) => P.map((p) => V(k + p) || 0), imp = g("import_w_"), exp = g("export_w_"), chg = g("rect_w_"), inv = g("inv_w_"), eps = P.map((p, i) => Math.min(w[i], V("eps_w_" + p) || 0));
  const pos = (x) => Math.max(0, Math.min(100, ((x - 160) / (270 - 160)) * 100)), any = (a) => a.some((x) => x > 20), add = (a) => a.reduce((x, y) => x + y, 0);
  setText("#limLow", T`${nf(lim.low)} В`);
  const td = (v, cls, ...more) => h("td", { class: cls || null }, ...(typeof v === "string" ? q(v) : [v]), ...more);
  const line = (label, a) => mxRow(label, [...a.map((x) => td(pw(x))), td(pw(add(a)), "tot")]);
  const group = (t) => h("tr", { class: "gh" }, h("th", { colspan: 5, scope: "rowgroup" }, t));
  const amps = P.map((p, i) => { const v = phaseV(p); return v > 20 ? all[i] / v : null; });
  const rows = [
    // the big number is all the phase carries: the house and what charges the battery
    mxRow(T("Потужність"), [...all.map((x) => td(pw(x))), td(pw(tot), "tot")], "big"),
    mxRow(T("Струм фази"), [...amps.map((a) => td(a == null ? "—" : T`${nf(a, 1)} А`)), td("")]),
    mxRow(T("Частка"), [...all.map((x) => td(tot > 50 ? `${Math.round((x / tot) * 100)} %` : "—")), td("")]),
    mxRow(T("Напруга мережі"), [...P.map((p) => { const v = V("grid_v_" + p); return td(v == null ? "—" : v < lim.dead ? T("немає") : T`${nf(v, 1)} В`, vCls(v),
      h("span", { class: "g" }, h("i", { class: "ok", style: `left:${pos(207)}%;width:${pos(253) - pos(207)}%` }), h("u", { style: `left:${pos(lim.low)}%` }), v > 50 ? h("i", { class: "dot", style: `left:${pos(v)}%` }) : null)); }),
      td(V("grid_hz") > 40 ? T`${nf(V("grid_hz"), 2)} Гц` : "—", "tot")]),
    mxRow(T("Струм на вводі"), [...P.map((p) => { const a = gridAmps(p), k = brk && a != null ? a / brk : 0;
      return td(a == null ? "—" : T`${nf(a, 1)} А`, k > 1 ? "bad" : k >= 0.9 ? "warn" : "", brk ? h("span", { class: "g" }, h("i", { style: `width:${Math.min(100, k * 100)}%` }), h("u", { style: "left:90%" })) : null, brk && a != null ? h("small", {}, `${Math.round(k * 100)} %`) : null); }), td(brk ? T`з ${nf(brk)} А` : "", "tot")]),
    group(T("Куди йде")), line(T("Дім · EPS"), eps), line(T("Дім · GRID"), w.map((x, i) => x - eps[i])), ...(any(chg) ? [line(T("Заряд батареї"), chg)] : []), ...(any(exp) ? [line(T("У мережу"), exp)] : []),
    ...(!n.off ? [group(T("Звідки")), line(T("З мережі"), imp), line(T("Від інвертора"), inv)] : [group(T("Звідки")), line(T("З резерву"), eps)])];
  const tb = mxTable([...P.map((p) => phL(p)), T("Разом")], rows); tb.classList.add("pc"); $("#pls").replaceChildren(tb);
  const lo = Math.min(...all), hi = Math.max(...all), skew = tot >= 50 && hi - lo > 1500 && hi > 1.5 * lo;
  $("#plSum").textContent = n.off ? (n.live ? T("інвертор відключився від мережі") : T("немає мережі")) : skew ? nb(T`перекіс: фаза ${"RST"[all.indexOf(hi)]} несе ${Math.round((hi / tot) * 100)} %`) : "";
  $("#plSum").className = skew || n.off ? "warn-t" : "muted";
  freshOutages();
}
function freshOutages() {
  const swKey = JSON.stringify(STATE.switches || null), changed = OUT && swKey !== lastSwKey;
  if (changed) lastSwKey = swKey;
  if (changed || Date.now() - lastOut > 120000) { lastOut = Date.now(); loadOutages().catch(() => { if (!OUT && VIEW === "outages") $("#outTl").replaceChildren(h("div", { class: "empty" }, T("Не вдалося завантажити історію"))); }); }
}
let brkKey = "", brkErr = "";
// the breaker's rating: kept by this app for its own warnings, nothing is written to the inverter
function renderBreaker() {
  const lim = STATE.breaker_a, key = `${lim}|${brkErr}`; if (key === brkKey) return; brkKey = key;
  setText("#nBrk", lim ? nb(T`${nf(lim)} А`) : T("не вказано"));
  $("#nCur").replaceChildren(h("div", { class: "brk" }, ...BREAKERS.map((a) => { const b = h("button", { class: "chip" + (a === lim ? " on" : ""), type: "button", "aria-pressed": String(a === lim), onclick: async () => {
    b.disabled = true; brkErr = "";
    try { NTF = await post("/api/notify/settings", { breaker_a: a === lim ? null : a }); STATE.breaker_a = NTF.settings.breaker_a; } catch (e) { brkErr = T`Не збережено: ${e.message}`; }
    brkKey = ""; renderBreaker();
  } }, T`${a} А`); return b; })), ...(brkErr ? [h("p", { class: "nmsg", role: "status" }, brkErr)] : []),
    h("p", { class: "hint" }, nb(T("За цим номіналом рахується відсоток на «Зараз» і приходить попередження: від 90 %, довше 45 секунд. Зберігається лише в цьому застосунку, в інвертор нічого не записується."))));
}
// the same sum over history: one series per phase, built point by point
function phaseHist(hist, withCharge = false) {
  const out = { step: hist.step, series: {} };
  for (const p of ["r", "s", "t"]) {
    const m = new Map();
    const add = (k, sg) => { for (const q of hist.series[k] || []) m.set(q[0], (m.get(q[0]) || 0) + sg * q[1]); };
    const eps = new Map((hist.series["eps_w_" + p] || []).map((q) => [q[0], q[1]]));
    PL_PLUS(p).forEach((k) => add(k, 1)); for (const t of eps.keys()) if (!m.has(t)) m.set(t, 0);
    PL_MINUS(p).forEach((k) => { if (!withCharge || !k.startsWith("rect_")) add(k, -1); });
    out.series["pl_" + p] = [...m.entries()].sort((a, b) => a[0] - b[0]).map(([t, v]) => { v = Math.max(0, v, eps.get(t) || 0); return [t, v, v, v]; });
  }
  return out;
}
// amps at the breaker over history: the larger of import and export over the voltage, like gridAmps(); nothing while there is no voltage
function ampHist(hist) {
  const out = { step: hist.step, series: {} };
  for (const p of PH) {
    const gv = hist.series["grid_v_" + p] || [], v = new Map(gv.map((q) => [q[0], supply(q)])), cutOff = new Set(gv.filter((q) => supply(q) !== q).map((q) => q[0])), ex = new Map((hist.series["export_w_" + p] || []).map((q) => [q[0], q]));
    out.series["amp_" + p] = (hist.series["import_w_" + p] || []).filter((q) => v.get(q[0])?.[1] > 50).map((q) => { const u = v.get(q[0])[1], e = ex.get(q[0]) || q, part = cutOff.has(q[0]); return [q[0], ...(part ? [3, 3, 3] : [1, 2, 3]).map((i) => Math.max(q[i], e[i]) / u)]; });
  }
  return out;
}
// one voltage reading of an interval in which the grid was there only for a part: the average with zeros would look like a sag
// that never was, so the voltage while there was one is taken
const supply = (q) => (q[2] < 50 && q[3] >= 150 ? [q[0], q[3], q[3], q[3]] : q);
const GV = PH.map((p) => "grid_v_" + p), AMP_KEYS = PH.flatMap((p) => ["import_w_" + p, "export_w_" + p]);
// What the background of a phase chart says: no grid, no phase, no readings. Taken from the voltage itself (whole intervals) and from
// the events (exact minutes, short outages). `hist` must hold the three voltages; a reading carries the middle of its interval.
function zonesOf(hist, evs, t0, t1) {
  const st = hist.step, hs = st / 2, d = GV.map((k) => new Map((hist.series[k] || []).map((q) => [q[0], q]))), ts = [...new Set(d.flatMap((m) => [...m.keys()]))].sort((a, b) => a - b);
  const none = (i, t) => { const q = d[i].get(t); return q ? q[3] < 50 : false; }, all = (t) => [0, 1, 2].every((i) => none(i, t));
  const Z = { gap: [], grid: [], ph: [] }, lim = Math.max(st * 1.9, 90);
  if (!ts.length) return Z;
  if (ts[0] - t0 > lim) Z.gap.push([t0, ts[0] - hs]);
  for (let i = 1; i < ts.length; i++) if (ts[i] - ts[i - 1] > lim) Z.gap.push([ts[i - 1] + hs, ts[i] - hs]);
  const end = ts[ts.length - 1]; if (t1 - end > lim) Z.gap.push([end + hs, t1]);
  const raw = { grid: [], R: [], S: [], T: [] }, open = {}, sorted = [...evs].sort(eventAscending);
  const close = (k, t) => { if (open[k] != null) { raw[k].push([open[k], t]); delete open[k]; } };
  for (const e of sorted) {
    const m = /^phase_(\w)_(\w+)$/.exec(e.code || "");
    if (e.code === "grid_lost") { for (const p of "RST") close(p, e.t); open.grid ??= e.t; } else if (e.code === "grid_back") {
      close("grid", e.t);
      for (const p of gridBackDead(e)) open[p] ??= e.t;
    }
    else if (m) { if (m[2] === "lost") open[m[1]] ??= e.t; else close(m[1], e.t); }
  }
  // still open: until the voltage is seen again, else until the last reading
  for (const k of Object.keys(open)) { const i = "RST".indexOf(k), back = ts.find((t) => t > open[k] + st && (k === "grid" ? !all(t) : !none(i, t))); close(k, back != null ? Math.max(open[k], back - hs) : t1 - end > lim ? Math.max(open[k], end + hs) : t1); }
  for (const t of ts) { const a = t - hs, b = Math.min(t1, t + hs + 1); if (all(t)) raw.grid.push([a, b]); else for (let i = 0; i < 3; i++) if (none(i, t)) raw["RST"[i]].push([a, b]); }
  const merge = (l) => { const o = []; for (const [a, b] of l.sort((x, y) => x[0] - y[0])) { const p = o[o.length - 1]; if (p && a <= p[1] + 1) p[1] = Math.max(p[1], b); else o.push([a, b]); } return o; };
  Z.grid = merge(raw.grid); for (const p of "RST") Z.ph.push(...merge(raw[p]).map(([a, b]) => [a, b, p]));
  return Z;
}
// ---------- "Мережа по фазах" on the start page: a day of one quantity, the figures of this moment, today's outages ----------
const NET = {
  volt: { l: T("Напруга"), preset: "Фази мережі", keys: GV, sr: (p) => "grid_v_" + p, hist: (x) => x, unit: "V", o: { band: false } },
  amp: { l: T("Струм"), preset: "Струм по фазах", keys: [...GV, ...AMP_KEYS], sr: (p) => "amp_" + p, hist: ampHist, unit: "A", o: { zero: true, band: false, fmt: ampTxt } },
  pow: { l: T("кВт"), preset: "Потужність по фазах", keys: [...GV, ...PL_KEYS], sr: (p) => "pl_" + p, hist: (x) => phaseHist(x, true), unit: "W", o: { zero: true, band: false, fmt: pw } } };
let netMode = "volt", NETD = {}, minV = null, lastOut = 0;
try { const m = localStorage.getItem("lux-net"); if (NET[m]) netMode = m; } catch {}
function ampTxt(v) { return T`${nf(v, 1)} А`; }
function setupNet() {
  $("#netMode").replaceChildren(...Object.entries(NET).map(([k, m]) => h("button", { class: k === netMode ? "on" : "", type: "button", "aria-pressed": String(k === netMode), "aria-label": k === "pow" ? T("Потужність") : null, onclick: () => {
    if (k === netMode) return;
    netMode = k; try { localStorage.setItem("lux-net", k); } catch {}
    setupNet(); hideTip(); if (STATE) renderPhases(now()); if (NETD[k]) netPlot.other(); else $("#netChart").classList.add("busy");
    freshNet();
  } }, m.l)));
}
const freshNet = () => { if (!(NETD[netMode] && netPlot.zoomed()) && !(Date.now() - (NETD[netMode]?.at || 0) < 120000)) loadNet(); };
let netBusy = "", netFail = 0;
async function fetchNet(mode, t0, t1, points) {
  const M = NET[mode], [raw, evs] = await Promise.all([api(`/api/history?keys=${M.keys.join(",")}&from=${t0}&to=${t1}&points=${points}`), api(`/api/events?from=${t0}&to=${t1}&kinds=grid,phase,backup`)]);
  return { t0, t1, step: raw.step, raw, evs, hist: M.hist(raw), zones: zonesOf(raw, evs, t0, t1) };
}
async function loadNet() {
  if (netBusy === netMode) return;                      // the same request is already on its way
  const mode = netBusy = netMode, my = seqNext("net"), t1 = Date.now() / 1000, first = !NETD[mode];
  try {
    const D = await fetchNet(mode, t1 - 86400, t1, Math.min(500, innerWidth * (innerWidth < 760 ? 0.7 : 0.4) | 0));
    NETD[mode] = { at: Date.now(), ...D };
    minV = GV.map((k) => { const l = (D.raw.series[k] || []).filter((q) => q[2] >= 50).map((q) => q[2]); return l.length ? Math.min(...l) : null; });
    if (VIEW !== "now" || !seqIs("net", my)) return;
    $("#netChart").classList.remove("busy"); if (first) netPlot.other(); else netPlot.fresh();
    if (STATE) renderPhases(now());
  } catch {
    if (!seqIs("net", my)) return;
    if (NETD[mode]) NETD[mode].at = Date.now() - 90000;  // the old picture stays, another try in half a minute
    else { NETD[mode] = null; $("#netChart").classList.remove("busy"); $("#netChart").replaceChildren(h("div", { class: "empty" }, T("Не вдалося завантажити історію"))); netFail = Date.now(); }
  } finally { if (netBusy === mode) netBusy = ""; }
}
function paintNet(D, t0, t1, zoomed) {
  const M = NET[netMode], box = $("#netChart"); if (!box.clientWidth) return;
  box.replaceChildren(chart(PH.map((p, i) => [M.sr(p), "RST"[i], `var(--${"RST"[i]})`]), cropHist(D.hist, t0, t1), M.unit, t0, t1, D.evs,
    { card: false, legend: false, zones: D.zones, ticks: ["backup"], zoomed, H: innerWidth >= 1100 ? 230 : innerWidth >= 760 ? 220 : 168, w: box.clientWidth, ...M.o }));
}
let dayKey = "";
const phRow = (l, cells, cls) => h("tr", { class: cls || null }, h("th", { scope: "row" }, l), ...cells.map((c) => (Array.isArray(c) ? h("td", { class: c[1] || null }, c[0], c[2] ? h("small", {}, c[2]) : null) : h("td", {}, c))));
const phTable = (rows) => h("table", { class: "ph" }, h("thead", {}, h("tr", {}, h("th"), ...PH.map((p) => h("td", {}, phL(p))))), h("tbody", {}, ...rows));
// near a limit a word stands under the number: the colour alone says nothing to those who do not tell colours apart
const voltCell = (v) => { if (v == null) return "—"; const lim = LIM(), c = vCls(v); return v < lim.dead ? [T("немає"), "bad txt"] : [nf(v), c, c ? (v > lim.high ? T("висока") : T("низька")) : ""]; };
const minCell = (m) => (m == null ? "—" : m < LIM().low ? [nf(m), "warn", T("низька")] : nf(m));
// the chosen quantity on top, then what explains it
function renderPhases(n) {
  if (!$("#netMode").children.length) setupNet();
  const brk = STATE.breaker_a, all = PH.map(phaseTotal), home = PH.map(phaseLoad), eps = PH.map((p, i) => Math.min(home[i], V("eps_w_" + p) || 0)), w = (a) => a.map((x) => nf(Math.round(x)));
  const tot = all.reduce((a, b) => a + b, 0), hi = Math.max(...all), lo = Math.min(...all), skew = tot >= 50 && hi - lo > 1500 && hi > 1.5 * lo;
  const amps = PH.map(gridAmps), part = amps.map((a) => (brk && a != null ? a / brk : null)), cls = (k) => (k > 1 ? "bad" : k >= 0.9 ? "warn" : "");
  const volt = (c) => phRow(T("Напруга, В"), PH.map((p) => voltCell(V("grid_v_" + p))), c), house = (c) => phRow(T("Дім разом, Вт"), w(home), c), onEps = phRow(T("з них EPS, Вт"), w(eps));
  const rows = netMode === "amp" ? [phRow(T("Струм, А"), amps.map((a, i) => (a == null ? "—" : [nf(a, 1), cls(part[i])])), "vv"), phRow(brk ? nb(T`Від ${nf(brk)} А, %`) : T("Від автомата, %"), part.map((k) => (k == null ? "—" : [nf(k * 100), cls(k)]))), volt()]
    : netMode === "pow" ? [phRow(T("Фаза разом, Вт"), w(all), "vv"), house(), onEps] : [volt("vv"), house(), onEps];
  const note = netMode === "amp" && !brk ? h("p", { class: "hint" }, h("a", { href: "#settings" }, T("Вказати автомат на вводі"))) : skew ? h("p", { class: "hint warn-t" }, nb(T`Перекіс: фаза ${"RST"[all.indexOf(hi)]} несе ${Math.round((hi / tot) * 100)} %`)) : null;
  $("#netTable").replaceChildren(phTable(rows), ...(note ? [note] : []));
  freshOutages();
  renderDay(n);
  if (!document.hidden && Date.now() - netFail > 30000) freshNet();
}
// today in one line; the line opens the week
function renderDay(n) {
  if (!OUT) return;
  const t = Date.now() / 1000, d0 = midnight(t), { iv, lost } = OUT, live = (l) => l.map(([a, b]) => [a, b >= OUT.t1 - 1 ? t : b]);
  const g = live(iv.grid).filter(([, b]) => b > d0), k = g.length, sw = STATE.switches?.today ?? OUT.sws.filter((x) => x >= d0).length, hot = STATE.switches?.flapping || (STATE.switches && STATE.switches.hour >= STATE.switches.warn_at);
  const ph = "RST".split("").map((p) => [p, clipSum(live(lost.filter((x) => x[2] === p)), d0, t)]).filter((x) => x[1] >= 1);
  const parts = [k ? T`${k} ${pl(k, T("відключення"), T("відключення"), T("відключень"))} на ${durS(clipSum(g, d0, t))}` : ph.length ? "" : T("мережа не зникала"), ...ph.map(([p, s]) => T`фази ${p} не було ${durS(s)}`), sw ? `${sw} ${pl(sw, T("перемикання"), T("перемикання"), T("перемикань"))}` : ""].filter(Boolean);
  const key = parts.join("|") + hot; if (key === dayKey) return; dayKey = key;
  const txt = parts.join(", "); $("#netDay").replaceChildren(h("b", { class: hot ? "warn-t" : null }, nb(txt[0].toUpperCase() + txt.slice(1))));
}
// ---------- one day's energy as a balance: sources on the left, uses on the right ----------
let balKey = "";
function renderBalance(d) {
  const box = $("#bal"), W = Math.max(280, Math.min(900, box.clientWidth || 340)), narrow = W < 460;
  const src = [[T("Сонце"), d.pv ?? 0, "sun"], [T("Мережа"), d.imp ?? 0, "grid"], [T("Батарея"), d.dis ?? 0, "bat"]];
  const use = [[T("Дім"), d.load ?? 0, "home"], [T("У батарею"), d.chg ?? 0, "bat"], [T("У мережу"), d.exp ?? 0, "grid"]];
  const tS = src.reduce((a, x) => a + x[1], 0), tU = use.reduce((a, x) => a + x[1], 0);
  if (tS - tU >= 0.05) use.push([T("Втрати"), tS - tU, "mut"]);
  const key = `${W}|${src.map((x) => x[1].toFixed(1))}|${use.map((x) => x[1].toFixed(1))}`;
  $("#balSum").textContent = T`${nf(Math.max(tS, tU), 1)} кВт·год`;
  if (key === balKey) return;
  balKey = key;
  const L = src.filter((x) => x[1] >= 0.05), R = use.filter((x) => x[1] >= 0.05);
  if (!L.length) { box.replaceChildren(h("div", { class: "empty" }, T("Ще нічого не пораховано"))); return; }
  const H = narrow ? 230 : 260, gap = 12, top = 6, tot = Math.max(tS, tU);
  const k = (H - top * 2 - gap * (Math.max(L.length, R.length) - 1)) / tot;
  const x0 = narrow ? 70 : 110, x2 = W - (narrow ? 96 : 150), nw = 10, xm = (x0 + x2) / 2;
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img",
    "aria-label": T`Прийшло: ${L.map((x) => `${x[0]} ${nf(x[1], 1)}`).join(", ")}; пішло: ${R.map((x) => `${x[0]} ${nf(x[1], 1)}`).join(", ")} кВт·год` });
  const midTop = top + (H - top * 2 - tot * k) / 2;
  const band = (ax, ay0, ay1, bx, by0, by1, c) => {
    const cx = (ax + bx) / 2;
    svg.append(s("path", { d: `M${ax},${ay0} C${cx},${ay0} ${cx},${by0} ${bx},${by0} L${bx},${by1} C${cx},${by1} ${cx},${ay1} ${ax},${ay1} Z`, fill: `var(--${c})`, "fill-opacity": 0.32 }));
  };
  const label = (x, y, anchor, name, v, c) => {
    svg.append(s("text", { x, y: y - 2, "text-anchor": anchor, class: "bl-n" }, name), s("text", { x, y: y + 14, "text-anchor": anchor, class: "bl-v" }, nf(v, 1)));
  };
  // labels keep at least 32 px apart, so small flows (export, losses) don't print over each other
  const place = (list) => { const ys = []; let last = -1e9; for (const c of list) { const v = Math.max(c, last + 32); ys.push(v); last = v; }
    const over = last - (H - 14); if (over > 0) for (let i = ys.length - 1, lim = H - 14; i >= 0; i--, lim -= 32) ys[i] = Math.min(ys[i], lim); return ys; };
  const side = (list, xa, xb, rx, lx, anchor, toMid) => {
    let y = top, m = midTop; const centers = [];
    for (const [, v, c] of list) {
      const hh = v * k;
      if (toMid) band(xa, y, y + hh, xb, m, m + hh, c); else band(xa, m, m + hh, xb, y, y + hh, c);
      svg.append(s("rect", { x: rx, y, width: nw, height: Math.max(2, hh), rx: 3, fill: `var(--${c})` }));
      centers.push(y + Math.max(2, hh) / 2); y += hh + gap; m += hh;
    }
    place(centers).forEach((ly, i) => label(lx, ly, anchor, list[i][0], list[i][1], list[i][2]));
  };
  side(L, x0 + nw, xm - nw / 2, x0, x0 - 10, "end", true);
  side(R, xm + nw / 2, x2, x2, x2 + nw + 10, "start", false);
  svg.append(s("rect", { x: xm - nw / 2, y: midTop, width: nw, height: tot * k, rx: 3, fill: "var(--text)", opacity: 0.85 }));
  box.replaceChildren(svg);
}

// Now-page charts: refreshed on open and once a minute.
const PW_RANGES = [[T("6 год"), 21600], [T("24 год"), 86400], [T("3 дні"), 259200]];
let pwRange = 86400, lastNowCharts = 0, lastWeek = 0, lastWidth = innerWidth;
let PWD = null;
// ---------- power: sun, battery, grid and house on one scale ----------
// (one field by the decision of the user; the sun is small next to the grid, so a line can be left alone and the scale follows it)
const ST_UP = [[["pv1_w", "pv2_w", "pv3_w"], T("Сонце"), "var(--sun)"], [["bat_discharge_w"], T("Розряд батареї"), "var(--bat)"], [["import_w_r", "import_w_s", "import_w_t"], T("З мережі"), "var(--grid)"]];
const ST_DN = [[["bat_charge_w"], T("Заряд батареї"), "var(--bat)"], [["export_w_r", "export_w_s", "export_w_t"], T("У мережу"), "var(--grid)"]];
const ST_LINE = [["home_w"], T("Дім"), "var(--home)"];
const ST_KEYS = [...new Set([...ST_UP, ...ST_DN].flatMap((x) => x[0])), "load_w", "eps_w_r", "eps_w_s", "eps_w_t"];
const LANES = [
  { k: "sun", l: T("Сонце"), c: "var(--sun)", up: ST_UP[0][0], now: (n) => n.pv },
  { k: "bat", l: T("Батарея"), c: "var(--bat)", up: ST_UP[1][0], dn: ST_DN[0][0], now: (n) => n.dis - n.chg, w: [T("віддає"), T("заряджається")] },
  { k: "grid", l: T("Мережа"), c: "var(--grid)", up: ST_UP[2][0], dn: ST_DN[1][0], now: (n) => n.imp - n.exp, w: [T("береться"), T("віддається")] },
  { k: "home", l: T("Дім"), c: "var(--home)", up: ST_LINE[0], now: () => PH.reduce((a, p) => a + phaseLoad(p), 0) }];
let laneOff = new Set(); try { laneOff = new Set(JSON.parse(localStorage.getItem("lux-lanes") || "[]").filter((k) => LANES.some((x) => x.k === k))); if (laneOff.size >= LANES.length) laneOff.clear(); } catch {}
const signed = (w) => (w < 0 && Math.round(w) ? "−" : "") + pw(Math.abs(w));
const kw = (v) => (v < 0 ? "−" : "") + (Math.abs(v) >= 1000 ? nf(Math.abs(v) / 1000, v % 1000 ? 1 : 0) + T("к") : nf(Math.abs(v)));
// without grid load_w reads 0 and the house lives on the backup output, so the house is the larger of the two
function pwHist(hist) {
  const eps = new Map(seriesData(hist, ["eps_w_r", "eps_w_s", "eps_w_t"]).map((p) => [p[0], p]));
  return { ...hist, series: { ...hist.series, home_w: (hist.series.load_w || []).map((p) => { const e = eps.get(p[0]); return e ? [p[0], ...[1, 2, 3].map((i) => Math.max(p[i], e[i]))] : p; }) } };
}
// names of the lines, under the chart. A press picks a line out (the others fade), the next one hides it, one more brings it back.
// While a finger is on the chart, the figures of the moment under it cover the head of the panel.
let laneTop = null;
const laneTime = (t) => new Date(t * 1000).toLocaleString(LOCALE, { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
function laneKeys(redraw) {
  const save = () => { try { localStorage.setItem("lux-lanes", JSON.stringify([...laneOff])); } catch {} redraw(); };
  const press = (k) => { if (laneOff.has(k)) { laneOff.delete(k); laneTop = null; } else if (laneTop !== k) laneTop = laneOff.size === LANES.length - 1 ? null : k; else { laneOff.add(k); laneTop = null; } save(); };
  const top = LANES.find((a) => a.k === laneTop), act = top ? [T`Лише ${top.l.toLowerCase()}`, () => { laneOff = new Set(LANES.map((a) => a.k).filter((k) => k !== laneTop)); laneTop = null; save(); }] : laneOff.size ? [T("Показати всі"), () => { laneOff.clear(); save(); }] : null;
  return h("div", { class: "lg", role: "group", "aria-label": T("Лінії графіка: натискання виділяє, друге ховає") }, ...LANES.map((a) => { const off = laneOff.has(a.k); return h("button", { type: "button", class: "key" + (laneTop === a.k ? " top" : laneTop && !off ? " dim" : ""), "data-k": a.k, style: `--c:${a.c}`, title: off ? T("Показати") : laneTop === a.k ? T("Сховати") : T("Виділити; ще раз — сховати"), "aria-pressed": String(!off), "aria-label": `${a.l}: ${off ? T("приховано") : laneTop === a.k ? T("виділено") : T("показано")}`, onclick: () => press(a.k) }, h("i"), a.l); }),
    act ? h("button", { type: "button", class: "key-all", "data-k": "all", onclick: act[1] }, act[0]) : h("p", { class: "lg-n" }));
}
// the unit, and what "below nought" means, only for what is in the picture
function laneNote(k, n) {
  const p = k.querySelector(".lg-n"); if (!p || !n) return;
  p.replaceChildren(h("span", {}, `${n.unit}; ${n.exp ? T("нижче нуля — заряд батареї і віддача в мережу") : T("батарея нижче нуля — заряд")}`), ...(n.sw ? [h("span", {}, h("i"), T("перехід на резерв"))] : []));
}
// the figures of a moment; without arguments they go away
function lanePick(read, t, vals, note) {
  if (!read) return; read.hidden = t == null; if (t == null) return;
  read.replaceChildren(h("p", {}, laneTime(t) + (note ? `, ${note}` : "")), h("div", {}, ...LANES.map((a) => { const v = vals.get(a.k); return h("span", { style: `--c:${a.c}`, "aria-label": a.l }, h("i"), v == null ? "—" : nb(signed(v))); })));
}
function drawLanes(box, ...args) {
  const f = box.contains(document.activeElement) ? document.activeElement.dataset.k : null, old = box.querySelector(".lg"), state = [...laneOff] + "|" + laneTop;
  const redraw = () => { const P = PLOTS.get(box); if (P?.data()) P.draw(...P.get()); else drawLanes(box, ...args); };
  hideTip(); const c = lanes(...args);
  // while a chart is dragged only the picture changes, the names stay
  if (old && old.dataset.s === state) { box.querySelector(".chart").replaceWith(c); laneNote(old, c.note); return; }
  const k = laneKeys(redraw); k.dataset.s = state; laneNote(k, c.note); box.replaceChildren(h("div", { class: "read", hidden: "" }), c, k); if (f) (box.querySelector(`[data-k="${f}"]`) || k.querySelector(".key")).focus();
}
// one field, one scale, four plain lines: the house below, then grid, battery and the sun on top; the scale stands on the right
function lanes(hist, t0, t1, evs, o = {}) {
  const W = Math.max(260, Math.min(1400, o.w || 340)), H = o.H, L = 0, R = 32, TOP = 8, B = 22, ORDER = ["home", "grid", "bat", "sun"];
  const wrap = h("div", { class: "chart" }), D = new Map(LANES.map((a) => {
    const m = new Map(), add = (keys, sg) => { for (const p of seriesData(hist, keys)) m.set(p[0], (m.get(p[0]) || 0) + sg * p[1]); };
    add(a.up, 1); if (a.dn) add(a.dn, -1);
    return [a.k, [...m.entries()].sort((x, y) => x[0] - y[0])];
  }));
  const sh = ORDER.filter((k) => !laneOff.has(k)).sort((a, b) => (a === laneTop) - (b === laneTop)).map((k) => LANES.find((a) => a.k === k));
  if (!sh.some((a) => D.get(a.k).length)) { wrap.append(h("div", { class: "empty" }, T("Немає даних за цей період"))); return wrap; }
  const x = (t) => L + ((t - t0) / (t1 - t0)) * (W - L - R), gap = Math.max(hist.step * 3, 90), id = "g" + ++gid;
  let hi = 0, lo = 0; for (const a of sh) for (const [t, v] of D.get(a.k)) if (t >= t0 && t <= t1) { hi = Math.max(hi, v); lo = Math.min(lo, v); }
  if (lo > -20) lo = 0; if (hi - lo < 100) hi = lo + 100;
  const n = Math.max(3, Math.round((H - TOP - B) / 40)), step = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000].find((q) => (hi - lo) / q <= n) || 50000, big = Math.max(hi, -lo) >= 1000;
  hi += (hi - lo) * 0.03; if (lo) lo -= (hi - lo) * 0.03;
  const y = (v) => TOP + (1 - (v - lo) / (hi - lo)) * (H - TOP - B);
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, class: "tipzone", role: "img", "aria-label": T`Графік потужності: ${sh.map((a) => a.l).join(", ")}` });
  svg.ax = { W, H, L, R, B }; clipBox(svg, id, L, 0, W - L - R, H);
  wrap.note = { unit: big ? T("кВт") : T("Вт"), exp: lo < 0 && sh.some((a) => a.k === "grid" && D.get("grid").some((p) => p[0] >= t0 && p[0] <= t1 && p[1] < -100)), sw: evs.some((e) => e.kind === "backup" && tickColor(e) && e.t >= t0 && e.t <= t1) };
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) svg.append(s("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), class: v === 0 ? "axis zero" : "axis" }), s("text", { x: W, y: y(v) + 4, class: "tick", "text-anchor": "end" }, (v < 0 ? "−" : "") + nf(Math.abs(v) / (big ? 1000 : 1), big && step < 1000 ? 1 : 0)));
  timeAxis(svg, t0, t1, x, H - B, W); evTicks(svg, evs.filter((e) => e.kind === "backup"), t0, t1, x, H - B);
  const ink = s("g", { "clip-path": `url(#${id})` }), under = [];
  for (const a of sh) {
    const d = D.get(a.k), g = s("g", { opacity: laneTop && laneTop !== a.k ? 0.2 : 1 }); let full = "", over = "", prev = null, pc = false;
    // where two lines run as one, the upper is broken into dashes, so that the colour of the lower is seen between them
    const close = (e) => Math.abs(e[1]) > (hi - lo) * 0.02 && under.some((m) => m.has(e[0]) && Math.abs(y(m.get(e[0])) - y(e[1])) < 2.5);
    d.forEach((e, j) => {
      const at = `${x(e[0]).toFixed(1)},${y(e[1]).toFixed(1)}`, c = close(e), cut = !prev || e[0] - prev[0] > gap;
      if (cut) { full += "M" + at; if (!d[j + 1] || d[j + 1][0] - e[0] > gap) g.append(s("circle", { cx: x(e[0]), cy: y(e[1]), r: 2.5, fill: a.c })); }
      else { const from = `M${x(prev[0]).toFixed(1)},${y(prev[1]).toFixed(1)}`; if (c && pc) { over += (over.endsWith(from.slice(1)) ? "" : from) + "L" + at; full += "M" + at; } else full += "L" + at; }
      prev = e; pc = c;
    });
    const line = (p, dash) => s("path", { d: p, fill: "none", stroke: a.c, "stroke-width": laneTop === a.k ? 2.4 : 1.8, "stroke-linejoin": "round", "stroke-linecap": dash ? "butt" : "round", ...(dash ? { "stroke-dasharray": "6 6" } : {}) });
    g.append(line(full)); if (over) g.append(line(over, !laneTop)); ink.append(g); under.push(new Map(d));
  }
  svg.append(ink);
  const cur = s("line", { y1: TOP, y2: H - B, class: "cursor", visibility: "hidden" }), dots = sh.map((a) => s("circle", { r: 4, fill: a.c, stroke: "var(--card)", "stroke-width": 2, visibility: "hidden" })); svg.append(cur, ...dots, axisGrip(svg));
  const read = () => wrap.parentElement?.querySelector(".read");
  const hide = () => { $("#tip").hidden = true; lanePick(read()); for (const e of [cur, ...dots]) e.setAttribute("visibility", "hidden"); };
  const move = (ev) => {
    const r = svg.getBoundingClientRect(), px = ((ev.clientX - r.left) / r.width) * W; if (px < L || px > W - R) return hideTip();
    const t = t0 + ((px - L) / (W - L - R)) * (t1 - t0), near = (d) => { let b = null; for (const p of d) if (!b || Math.abs(p[0] - t) < Math.abs(b[0] - t)) b = p; return b && Math.abs(b[0] - t) <= gap ? b : null; };
    const at = new Map(LANES.map((a) => [a.k, near(D.get(a.k))])), ev3 = evs.filter((e) => Math.abs(e.t - t) < (t1 - t0) / 60 && tickColor(e));
    cur.setAttribute("x1", px); cur.setAttribute("x2", px); cur.setAttribute("visibility", "visible");
    sh.forEach((a, i) => { const b = at.get(a.k); dots[i].setAttribute("visibility", b && b[0] >= t0 && b[0] <= t1 ? "visible" : "hidden"); if (b) { dots[i].setAttribute("cx", x(b[0])); dots[i].setAttribute("cy", y(b[1])); } });
    if (ev.pointerType === "touch") {                                     // no window over the picture: the names above show the figures
      if (tipHide !== hide) { hideTip(); cur.setAttribute("visibility", "visible"); tipHide = hide; }
      return lanePick(read(), t, new Map([...at].map(([k, b]) => [k, b?.[1]])), ev3.some((e) => e.kind === "backup") ? T("перехід на резерв") : "");
    }
    const rows = LANES.map((a) => { const b = at.get(a.k); return `<i style="background:${a.c}"></i>${a.l}: ` + (b ? `<b>${pw(Math.abs(b[1]))}</b>${a.w && Math.abs(b[1]) >= 5 ? ` <span class="m">${a.w[b[1] < 0 ? 1 : 0]}</span>` : ""}` : T`<span class="m">немає даних</span>`); });
    placeTip(ev, r, `<div class="m">${laneTime(t)}</div>${rows.join("<br>")}${ev3.slice(0, 3).map((e) => `<div class="m">${hm(e.t)} ${esc(commas(e.text))}</div>`).join("")}`, hide);
    // beside the pointer and inside the card, never over the names
    const tip = $("#tip"), c = (svg.closest(".sec") || svg).getBoundingClientRect(), w = tip.offsetWidth, left = ev.clientX + 16 + w <= c.right - 6 ? ev.clientX + 16 : ev.clientX - 16 - w;
    tip.style.left = Math.max(c.left + 6, left) + "px"; tip.style.top = Math.max(8, Math.min(innerHeight - tip.offsetHeight - 8, Math.max(r.top + 4, ev.clientY - tip.offsetHeight / 2))) + "px";
  };
  svg.addEventListener("pointermove", move); svg.addEventListener("pointerdown", move);
  for (const t of ["pointerleave", "pointerup", "pointercancel"]) svg.addEventListener(t, (ev) => { if (t === "pointerleave" || ev.pointerType === "touch") hideTip(); });
  wrap.append(svg); return wrap;
}

function setupPwRange() {
  $("#pwRange").replaceChildren(...PW_RANGES.map(([l, sec]) => h("button", { class: sec === pwRange ? "on" : "", type: "button", "aria-pressed": String(sec === pwRange), onclick: () => { pwRange = sec; setupPwRange(); if (PWD) pwPlot.home(); loadNowCharts(); } }, l)));
}
// ---------- outages: grid lost / on backup / low phase voltage, per day ----------
let OUT = null, lastSwKey = "";
const midnight = (t) => dayStart(t);
const eventAscending = (a, b) => a.t - b.t || a.id - b.id;
// Older grid_back records can contain a missing phase without a separate phase_lost event.
function gridBackDead(e) {
  return [..."RST"].filter((p) => {
    const v = e.data?.["grid_v_" + p.toLowerCase()];
    return Number.isFinite(v) && v < LIM().dead;
  });
}
function eventPage(query, limit, before) {
  const params = new URLSearchParams(query);
  params.set("limit", limit);
  if (before) {
    params.set("before_t", before.t);
    params.set("before_id", before.id);
  }
  return api("/api/events?" + params);
}
const durS = (sec) => { if (sec < 59.5) return T`${Math.round(sec)} с`; const m = Math.round(sec / 60); return m < 60 ? T`${m} хв` : T`${Math.floor(m / 60)} год${m % 60 ? T` ${m % 60} хв` : ""}`; };
async function loadOutages() {
  const my = seqNext("out");
  const t1 = Date.now() / 1000, d0 = dayStart(t1, 6);
  const q = { from: d0, to: t1, kinds: "grid,phase,backup" }, limit = 5000;
  const [seed, first] = await Promise.all([api("/api/events/outage-start?before=" + d0), eventPage(q, limit)]);
  const evs = [...first];
  for (let page = first; page.length === limit && seqIs("out", my);) {
    page = await eventPage(q, limit, page.at(-1));
    evs.push(...page);
  }
  if (!seqIs("out", my)) return;
  const iv = { grid: [], backup: [], low: [] }, open = {}, gone = {}, lost = [];
  const begin = (k, t) => { if (open[k] == null) open[k] = t; };
  const end = (k, t, into) => {
    if (open[k] != null && open[k] < t) iv[into].push([open[k], t]);
    delete open[k];
  };
  const phase = (p, state, t) => {
    if (state === "lost") gone[p] ??= t;
    else if (gone[p] != null) {
      if (gone[p] < t) lost.push([gone[p], t, p]);
      delete gone[p];
    }
    if (state === "low" || state === "lost") begin("ph" + p, t);
    else end("ph" + p, t, "low");
  };
  for (const e of seed.concat(evs.sort(eventAscending))) {
    const c = e.code, m = /^phase_([RST])_(lost|low|high|ok)$/.exec(c);
    if (c === "grid_lost") { for (const p of "RST") phase(p, "ok", e.t); begin("grid", e.t); }
    else if (c === "grid_back") {
      end("grid", e.t, "grid");
      for (const p of gridBackDead(e)) phase(p, "lost", e.t);
    }
    else if (c === "backup_on") begin("backup", e.t); else if (c === "backup_off") end("backup", e.t, "backup");
    else if (m && open.grid == null) phase(m[1], m[2], e.t);
  }
  // close what is still open only if the live state agrees
  const n = STATE ? now() : null, lim = LIM();
  const gridSince = open.grid != null && n?.ph.every(({ v }) => Number.isFinite(v) && v < lim.dead) ? open.grid : null;
  const backupSince = open.backup != null && n?.off ? open.backup : null;
  if (gridSince != null) iv.grid.push([gridSince, t1]);
  if (backupSince != null) iv.backup.push([backupSince, t1]);
  for (const { n: p, v } of n?.ph || []) {
    if (!Number.isFinite(v)) continue;
    if (open["ph" + p] != null && v < lim.low + lim.hyst) iv.low.push([open["ph" + p], t1]);
    if (gone[p] != null && v < lim.dead) lost.push([gone[p], t1, p]);
  }
  const sws = evs.filter((e) => e.code === "backup_on" || e.code === "backup_off").map((e) => e.t);
  OUT = { iv, lost, sws, d0, t1, backupSince, gridSince };
  if (VIEW === "outages") renderOutages(); else if (VIEW === "now" && STATE) renderDay(now());
}
function clipSum(list, a, b) { let s = 0; for (const [x, y] of list) s += Math.max(0, Math.min(y, b) - Math.max(x, a)); return s; }
function renderOutages() {
  if (!OUT) return;
  const { iv, d0, t1 } = OUT, today = midnight(t1);
  const cnt = (list, a) => list.filter(([x, y]) => y > a).length;
  const sws = (a, b = Infinity) => OUT.sws.filter((x) => x >= a && x < b).length;
  const stat = (label, big, sub, cls) => h("div", { class: cls || null }, h("dt", {}, label), h("dd", {}, nb(big)), h("em", {}, nb(sub)));
  const sw = STATE?.switches || { hour: 0, today: sws(today), warn_at: 6 }, hot = sw.flapping || sw.hour >= sw.warn_at;
  $("#outStats").replaceChildren(
    stat(T("Відключень"), String(cnt(iv.grid, d0)), T`сьогодні ${cnt(iv.grid, today)}`, cnt(iv.grid, today) ? "bad" : ""),
    stat(T("Без мережі"), durS(clipSum(iv.grid, d0, t1)), T`сьогодні ${durS(clipSum(iv.grid, today, t1))}`),
    stat(T("На резерві"), durS(clipSum(iv.backup, d0, t1)), T`сьогодні ${durS(clipSum(iv.backup, today, t1))}`),
    stat(T("Перемикань"), String(sws(d0)), T`сьогодні ${sw.today}, за годину ${sw.hour}`, hot ? "bad" : ""),
    stat(T("Низька напруга"), durS(clipSum(iv.low, d0, t1)), T("разом із часом без фази")));
  $("#outNow").textContent = OUT.gridSince ? T`мережі немає ${durS(t1 - OUT.gridSince)}` : OUT.backupSince ? T`на резерві ${durS(t1 - OUT.backupSince)}` : "";
  const rows = [];
  for (let i = 6; i >= 0; i--) {
    const a = dayStart(t1, 6 - i), b = dayStart(t1, 5 - i), pos = (t) => ((Math.max(a, Math.min(b, t)) - a) / (b - a)) * 100;
    const seg = (list, cls) => list.filter(([x, y]) => y > a && x < b && x < t1).map(([x, y]) => h("i", { class: cls, style: `left:${pos(x)}%;width:max(2px,${pos(Math.min(y, t1)) - pos(x)}%)` }));
    const lbl = i === 6 ? T("Сьогодні") : new Date(a * 1000).toLocaleDateString(LOCALE, { weekday: "short", day: "numeric" });
    const track = h("div", { class: "trk tipzone" }, b > t1 ? h("i", { class: "fut", style: `left:${pos(t1)}%;right:0` }) : null,
      ...seg(iv.low, "lo"), ...seg(iv.backup, "bk"), ...seg(iv.grid, "gd"));
    track.addEventListener("pointermove", (ev) => outTip(ev, track, a, b));
    track.addEventListener("pointerdown", (ev) => outTip(ev, track, a, b));
    track.addEventListener("pointerleave", onLeave(hideTip));
    const nsw = sws(a, b);
    rows.push(h("div", { class: "tl-r" }, h("span", {}, lbl), track, h("b", { class: "n" + (nsw >= 12 ? " hot" : ""), title: T("перемикань за день") }, nsw ? String(nsw) : "")));
  }
  rows.push(h("div", { class: "tl-r ax" }, h("span"), h("div", {}, ...["0", "6", "12", "18", "24"].map((x) => h("em", {}, x))), h("em", { class: "n" }, T("перем."))));
  $("#outTl").replaceChildren(...rows);
}
function outTip(ev, track, a, b) {
  const r = track.getBoundingClientRect(), t = a + ((ev.clientX - r.left) / r.width) * (b - a), tol = (6 / r.width) * (b - a);
  const hit = [];
  for (const [k, l] of [["grid", T("Мережі немає")], ["backup", T("На резерві")], ["low", T("Низька напруга")]])
    for (const [x, y] of OUT.iv[k]) if (t >= x - tol && t <= y + tol) hit.push(`<b>${l}</b> ${hm(x)}–${y >= OUT.t1 - 1 ? T("зараз") : hm(y)} <span class="m">${durS(y - x)}</span>`);
  if (!hit.length) return hideTip();
  placeTip(ev, r, `<div class="m">${new Date(t * 1000).toLocaleDateString(LOCALE, { weekday: "long", day: "numeric", month: "long" })}</div>${hit.slice(0, 5).join("<br>")}`);
}

// ---------- energy per day (7 days) ----------
const WK = [["pv", ["e_pv1_day", "e_pv2_day", "e_pv3_day"], T("Сонце"), "var(--sun)"], ["imp", ["e_import_day"], T("З мережі"), "var(--grid)", T("Взято")],
  ["load", ["e_load_day"], T("Дім"), "var(--home)"], ["chg", ["e_chg_day"], T("Заряд"), "var(--bat)"], ["dis", ["e_dischg_day"], T("Розряд"), "var(--bat)"], ["exp", ["e_export_day"], T("У мережу"), "var(--grid)", T("Віддано")]];
let WEEK = null, wkSel = 6;
async function loadWeek() {
  const my = seqNext("week");
  const t1 = Date.now() / 1000, d0 = dayStart(t1, 6), dayKey = [0, 1, 2, 3, 4, 5].map((i) => dayStart(t1, 6 - i)).join();
  let memo = null; try { memo = JSON.parse(localStorage.getItem("lux-week-1")); } catch {}
  const past = memo?.key === dayKey ? memo.days : null;
  const hist = past ? null : await api(`/api/history?keys=${WK.flatMap((x) => x[1]).join(",")}&from=${d0}&to=${t1}&points=700`);
  if (!seqIs("week", my)) return;
  lastWeek = Date.now();
  const days = Array.from({ length: 7 }, (_, i) => ({ a: dayStart(t1, 6 - i), b: dayStart(t1, 5 - i) }));
  if (past) past.forEach((p, i) => Object.assign(days[i], p));
  else for (const d of days) for (const [k, keys] of WK) {
    let tot = null;
    for (const key of keys) {
      let mx = null;
      for (const p of hist.series[key] || []) if (p[0] > d.a + hist.step && p[0] < d.b) mx = Math.max(mx ?? 0, p[3]);
      if (mx != null) tot = (tot ?? 0) + mx;
    }
    d[k] = tot;
  }
  if (!past) try { localStorage.setItem("lux-week-1", JSON.stringify({ key: dayKey, days: days.slice(0, 6) })); } catch {}
  WEEK = days; wkKey = ""; renderEnergy();
}
let wkKey = "";
const dayName = (d, i, o) => (i === 6 ? T("сьогодні") : new Date(d.a * 1000).toLocaleDateString(LOCALE, o));
function renderEnergy() {
  if (VIEW !== "energy" || !STATE) return;
  const kv = (l, v) => h("div", {}, h("dt", {}, l), h("dd", {}, nf(v)));
  $("#totals").replaceChildren(kv(T("Сонце"), sum("e_pv1_total", "e_pv2_total", "e_pv3_total")), kv(T("З мережі"), V("e_import_total")), kv(T("Спожив дім"), V("e_load_total")), kv(T("Заряд батареї"), V("e_chg_total")),
    kv(T("Розряд батареї"), V("e_dischg_total")), kv(T("У мережу"), V("e_export_total")), kv(T("Через EPS під час відключень"), V("e_eps_total")));
  if (!WEEK) return renderBalance(todayE());             // the days before today are still loading
  for (const [k, v] of Object.entries(todayE())) if (v != null) WEEK[6][k] = v;       // live counters are newer than history
  const d = WEEK[wkSel], key = JSON.stringify([WEEK, wkSel, innerWidth]);
  if (key === wkKey) return; wkKey = key;
  drawWeek();
  $("#balTitle").textContent = wkSel === 6 ? T("Баланс за сьогодні") : T`Баланс, ${dayName(d, wkSel, { weekday: "long", day: "numeric", month: "long" })}`;
  if (d.pv == null && d.imp == null) { balKey = ""; $("#balSum").textContent = ""; $("#bal").replaceChildren(h("div", { class: "empty" }, T("За цей день немає даних"))); } else renderBalance(d);
  const S7 = (k) => WEEK.reduce((a, x) => a + (x[k] || 0), 0);
  $("#tot7").replaceChildren(...[["sun", T("Сонце дало"), "pv"], ["grid", T("Взято з мережі"), "imp"], ["home", T("Спожив дім"), "load"], ["charge", T("Заряджено батарею"), "chg"], ["discharge", T("Віддала батарея"), "dis"], ...(S7("exp") >= 0.05 ? [["grid", T("Віддано в мережу"), "exp"]] : [])].map(([i, l, k]) => h("div", {}, ico(i), h("dt", {}, l), h("dd", {}, nf(S7(k), 1)))));
  $("#wkTable").replaceChildren(mxTable(WK.map((x) => x[4] ?? x[2]), WEEK.map((x, i) => mxRow(dayName(x, i, { weekday: "short", day: "numeric" }), WK.map(([k]) => h("td", {}, nf(x[k], 1))), i === wkSel ? "sel" : null)).reverse()));
}
function drawWeek() {
  const days = WEEK, box = $("#week"), W = Math.max(260, box.clientWidth || 312), H = innerWidth >= 1100 ? 250 : 190, R = 28, B = 24, TOP = 8;
  const mx = Math.max(1, ...days.flatMap((d) => [d.pv ?? 0, d.imp ?? 0, d.load ?? 0])), step = [1, 2, 5, 10, 20, 25, 50, 100].find((st) => mx / st <= 4) || 200, top = Math.ceil(mx / step) * step;
  const y = (v) => TOP + (1 - v / top) * (H - TOP - B), bw = (W - R) / 7, w = Math.min(16, Math.max(6, bw * 0.17)), g1 = w * 1.22;
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, class: "tipzone", role: "group", "aria-label": T("Енергія за 7 днів") }), focused = document.activeElement?.closest?.(".wk")?.dataset.i, front = [];
  for (let v = 0; v <= top; v += step) svg.append(s("text", { x: W, y: y(v) + 4, class: "tick", "text-anchor": "end" }, v));
  days.forEach((d, i) => {
    const cx = bw * i + bw / 2, has = d.pv != null || d.imp != null;
    const g = s("g", { class: "wk" + (i === wkSel ? " sel" : ""), "data-i": i, tabindex: 0, role: "button", "aria-pressed": String(i === wkSel), "aria-label": `${dayName(d, i, { weekday: "long", day: "numeric" })}: ${has ? WK.map(([k, , l]) => `${l} ${nf(d[k], 1)}`).join(", ") : T("немає даних")}` });
    g.append(s("rect", { class: "hit", x: bw * i + 2, y: 0, width: bw - 4, height: H, rx: 6 }));
    for (let v = 0; v <= top; v += step) g.append(s("line", { x1: bw * i, x2: bw * (i + 1), y1: y(v), y2: y(v), class: v ? "axis" : "axis zero" }));
    if (has) [["pv", "sun"], ["imp", "grid"], ["load", "home"]].forEach(([k, c], j) => { const v = d[k] ?? 0; if (v > 0) g.append(s("rect", { x: cx + (j - 1) * g1 - w / 2, y: y(v), width: w, height: Math.max(1, y(0) - y(v)), rx: 1.5, fill: `var(--${c})` })); });
    g.append(s("text", { x: cx, y: H - 7, class: "tick", "text-anchor": "middle" }, new Date(d.a * 1000).toLocaleDateString(LOCALE, { weekday: "short" })));
    g.addEventListener("click", () => { wkSel = i; hideTip(); renderEnergy(); });
    g.addEventListener("pointerenter", (ev) => { if (ev.pointerType !== "touch") placeTip(ev, svg.getBoundingClientRect(),
      `<div class="m">${new Date(d.a * 1000).toLocaleDateString(LOCALE, { weekday: "long", day: "numeric", month: "long" })}</div>` +
      (has ? WK.map(([k, , l, c]) => T`<i style="background:${c}"></i>${l}: <b>${nf(d[k], 1)} кВт·год</b>`).join("<br>") : T`<span class="m">немає даних</span>`)); });
    g.addEventListener("pointerleave", onLeave(hideTip));
    svg.append(g);
  });
  box.replaceChildren(svg, h("div", { class: "legend nt" }, ...[["sun", T("Сонце")], ["grid", T("З мережі")], ["home", T("Дім")]].map(([c, l]) => h("span", {}, h("i", { style: `background:var(--${c})` }), l))));
  if (focused != null) svg.querySelector(`[data-i="${focused}"]`)?.focus();
}

async function fetchPw(t0, t1, points) {
  const [hp, evs] = await Promise.all([api(`/api/history?keys=${ST_KEYS.join(",")}&from=${t0}&to=${t1}&points=${points}`), api(`/api/events?from=${t0}&to=${t1}&kinds=grid,phase,backup,fault`)]);
  return { t0, t1, step: hp.step, hist: pwHist(hp), evs };
}
async function loadNowCharts() {
  if (!STATE) return;                                   // the first live message triggers it
  if (!$("#pwRange").children.length) setupPwRange();
  const t1 = Date.now() / 1000, my = seqNext("pw");
  lastNowCharts = Date.now();
  try {
    const D = await fetchPw(t1 - pwRange, t1, Math.min(600, innerWidth * (innerWidth < 760 ? 0.8 : 0.7) | 0));
    if (!seqIs("pw", my)) return;
    PWD = D; if (VIEW === "now") pwPlot.fresh();        // left the page meanwhile: hidden boxes have no width to draw into
  } catch { if (seqIs("pw", my) && !PWD) $("#pwChart").replaceChildren(h("div", { class: "empty" }, T("Не вдалося завантажити історію"))); }
}
// beside the forecast and the phases there is room for a taller chart
const lanesH = () => (innerWidth < 1100 ? 250 : $("#sunNext").hidden || $(".duo").clientWidth < 900 ? 300 : 580);

// ---------- charts ----------
const RANGES = [[T("1 год"), 3600], [T("6 год"), 21600], [T("24 год"), 86400], [T("3 дні"), 259200], [T("7 днів"), 604800]];
const RST = (k, a = ["R", "S", "T"]) => PH.map((p, i) => [k + p, a[i], `var(--${"RST"[i]})`]);
const PRESETS = {
  "Потужність": [[ST_KEYS, T("Баланс"), "var(--acc)"]],
  "Потужність по фазах": RST("pl_"), "Навантаження по фазах": RST("pl_"), "Імпорт по фазах": RST("import_w_"), "Резерв по фазах": RST("eps_w_"),
  "Фази мережі": RST("grid_v_"), "Струм по фазах": RST("amp_"), "Вихід EPS": RST("eps_v_"),
  "Частота": [["grid_hz", T("Мережа"), "var(--grid)"], ["eps_hz", "EPS", "var(--eps)"]],
  "Заряд батареї": [["soc", "SOC", "var(--bat)"]],
  "Струм батареї": [["bat_a", T("Струм"), "var(--grid)"]],
  "Комірки": [["cell_v_max", T("макс"), "var(--T)"], ["cell_v_min", T("мін"), "var(--grid)"]],
  "Температури": [["t_radiator1", T("Радіатор 1"), "var(--home)"], ["t_radiator2", T("Радіатор 2"), "var(--eps)"], ["cell_t_max", T("Комірки"), "var(--bat)"]],
};
// what to show, grouped by the question: [group, [[preset, short name], …]]
const PICKS = [[T("Потужність"), [["Потужність", T("Усе")], ["Потужність по фазах", T("Фази")], ["Навантаження по фазах", T("Дім")], ["Резерв по фазах", "EPS"], ["Імпорт по фазах", T("Імпорт")]]],
  [T("Мережа"), [["Фази мережі", T("Напруга")], ["Струм по фазах", T("Струм")], ["Частота", T("Частота")]]],
  [T("Батарея"), [["Заряд батареї", T("Заряд")], ["Струм батареї", T("Струм")], ["Комірки", T("Комірки")]]], [T("Інше"), [["Температури", T("Температури")], ["Вихід EPS", T("Напруга EPS")]]]];
const ZERO = new Set(["Імпорт по фазах", "Резерв по фазах", "Навантаження по фазах", "Потужність по фазах", "Заряд батареї"]);   // the scale starts at nought
let range = 86400, preset = "Потужність", custom = null, chartAt = null;
const keysOf = (sr) => (Array.isArray(sr[0]) ? sr[0] : [sr[0]]);

function setupCharts() {
  const go = () => { setupCharts(); loadCharts(); }, chip = (l, on, fn) => h("button", { class: "chip" + (on ? " on" : ""), type: "button", "aria-pressed": String(on), onclick: fn }, l);
  const top = custom ? [chip(fName(FIELDS[custom]) ?? custom, true, () => { custom = null; go(); })] : [];
  $("#ranges").replaceChildren(...RANGES.map(([l, sec]) => h("button", { class: sec === range ? "on" : "", type: "button", "aria-pressed": String(sec === range), onclick: () => { range = baseRange = sec; chartAt = null; go(); } }, l)));
  $("#presets").replaceChildren(...(top.length ? [h("div", { class: "pk one" }, h("div", {}, ...top))] : []),
    ...PICKS.map(([g, list]) => h("div", { class: "pk", role: "group", "aria-label": g }, h("span", {}, g), h("div", {}, ...list.map(([p, l]) => chip(l, p === preset && !custom, () => { preset = p; custom = null; go(); }))))));
}
let LAST = null, WIDE = null, FULL = false, baseRange = range;
const winOf = () => { const t1 = chartAt ? chartAt + range / 2 : Date.now() / 1000; return [t1 - range, t1]; };
const chartH = (n) => FULL ? Math.max(170, (innerHeight - $("#zoom").offsetHeight - $("#stage .zbar").offsetHeight - 34) / n - 74) : innerWidth >= 1100 ? (n > 1 ? 300 : 420) : Math.max(260, Math.min(440, innerHeight * 0.42)) / (n > 1 ? 1.4 : 1);
function drawCharts(t0, t1) {
  if (!LAST) return;
  const cov = (d) => d.t0 <= t0 + 1 && d.t1 >= t1 - 60, D = !cov(LAST) && WIDE?.key === LAST.key ? WIDE : LAST;      // zoomed out past the fine data: the wider picture until new data comes
  const { series, isPl, isAmp, isPw, evs, zones, zero } = D, hist = cropHist(D.hist, t0, t1), box = $("#chartBox"), byUnit = {}, w = box.clientWidth; if (!w) return;
  for (const sr of series) { const u = isPl ? "W" : isAmp ? "A" : FIELDS[keysOf(sr)[0]]?.unit || ""; (byUnit[u] ??= []).push(sr); }
  const n = Object.keys(byUnit).length;
  if (isPw) drawLanes(box, hist, t0, t1, evs, { H: FULL ? Math.max(170, innerHeight - $("#zoom").offsetHeight - $("#stage .zbar").offsetHeight - (box.querySelector(".lg")?.offsetHeight || 34) - 34) : Math.max(chartH(1), 320), w });
  else box.replaceChildren(...Object.entries(byUnit).map(([u, srs]) => chart(srs, hist, u, t0, t1, evs, { band: !zero, zero: zero || isAmp, H: chartH(n), w, zones, zoomed: histPlot.zoomed(), fmt: u === "W" || u === T("Вт") ? pw : isAmp ? ampTxt : null })));
  $("#zTitle").textContent = `${FULL ? (custom ? fName(FIELDS[custom]) ?? custom : T(preset)) + " · " : ""}${spanTxt(t0, t1)}`;
}
async function loadCharts() {
  const box = $("#chartBox"), my = seqNext("charts");
  lastChart = Date.now();
  const series = custom ? [[custom, fName(FIELDS[custom]) ?? custom, "var(--acc)"]] : PRESETS[preset];
  const [t0, t1] = winOf(), more = histPlot.zoomed() ? (t1 - t0) * 0.3 : 0, a = t0 - more, b = Math.min(Date.now() / 1000, t1 + more);   // zoomed: a margin on both sides, so that a drag has something to show
  histPlot.bar();
  if (!box.children.length) box.replaceChildren(h("div", { class: "empty" }, T("Завантаження…")));
  box.classList.add("busy");                            // the previous chart stays, dimmed, until the new one is ready
  try {
    const isPl = !custom && ["Навантаження по фазах", "Потужність по фазах"].includes(preset), isAmp = !custom && preset === "Струм по фазах", isPw = !custom && preset === "Потужність";
    const keys = isPl ? [...GV, ...PL_KEYS] : isAmp ? NET.amp.keys : [...new Set(series.flatMap(keysOf))];
    let [hist, evs] = await Promise.all([
      api(`/api/history?keys=${keys.join(",")}&from=${a}&to=${b}&points=${Math.round(Math.min(900, innerWidth * (innerWidth < 760 ? 0.8 : 0.8) * (more ? 1.5 : 1)))}`),
      api(`/api/events?from=${a}&to=${b}&kinds=grid,phase,backup,fault,warning,gridcode,mode,link,setting`),
    ]);
    if (!seqIs("charts", my)) return;
    box.classList.remove("busy");
    const zones = GV.every((k) => hist.series[k]) ? zonesOf(hist, evs, a, b) : null;
    if (isPw) hist = pwHist(hist);
    if (isAmp) hist = ampHist(hist);
    if (isPl) hist = phaseHist(hist, preset === "Потужність по фазах");
    const key = custom || preset; LAST = { key, t0: a, t1: b, series, hist, evs, isPl, isAmp, isPw, zones, zero: !custom && ZERO.has(preset) };
    if (WIDE?.key !== key || b - a >= (WIDE.t1 - WIDE.t0) * 0.9) WIDE = LAST;
    hist = cropHist(hist, t0, t1, false);
    const shownSrs = isPw ? [...ST_UP, ST_LINE, ...ST_DN] : series;
    renderCStats(shownSrs, hist, isPw); CHT = { srs: shownSrs, hist, isPw, t0, t1 }; fillTable();
    drawCharts(t0, t1);
  } catch { if (seqIs("charts", my)) { box.classList.remove("busy"); box.replaceChildren(h("div", { class: "empty" }, T("Не вдалося завантажити історію. Оберіть період ще раз."))); } }
}
// ---------- one zoom for every chart, right on the page ----------
// Mouse: the wheel zooms around the pointer, a drag moves the time, a drag of the time axis stretches it, a double click returns to the
// day. Touch: two fingers zoom and move, one finger scrolls the page. Keys: arrows, + and −, Home. What is loaded is redrawn at once;
// finer data is asked for only after a pause, so that the gateway and the dongle are left in peace.
const Z_MIN = 300, Z_MAX = 604800, PLOTS = new Map(), HOVER = matchMedia("(hover: hover) and (pointer: fine)");
const spanTxt = (a, b) => { const day = new Date(a * 1000).toDateString() === new Date(b * 1000).toDateString(), f = (t) => new Date(t * 1000).toLocaleString(LOCALE, { ...(day ? {} : { day: "2-digit", month: "2-digit" }), hour: "2-digit", minute: "2-digit" }); return `${f(a)} – ${f(b)}`; };
const backTxt = (len) => T`Повернути ${len === 86400 ? T("добу") : len < 86400 ? T`${Math.round(len / 3600)} год` : `${Math.round(len / 86400)} ${days(Math.round(len / 86400))}`}`;
let wheel = { t: 0, box: null, used: false, pointed: false, x: 0, y: 0 };
addEventListener("pointermove", (e) => { if (e.pointerType === "mouse" && (e.clientX !== wheel.x || e.clientY !== wheel.y)) { wheel.pointed = true; wheel.x = e.clientX; wheel.y = e.clientY; } }, { capture: true, passive: true });
// A turn of the wheel belongs to whatever it started over. A chart that slid under a resting pointer while the page was scrolled does
// not take the wheel until the mouse is moved.
addEventListener("wheel", (e) => {
  const n = performance.now(), fresh = n - wheel.t > 350; wheel.t = n; if (!fresh) return;
  const box = e.target.closest?.("svg.tipzone") ? [...PLOTS.keys()].find((b) => b.contains(e.target)) : null;
  wheel.box = box && wheel.pointed ? box : null; wheel.used = false; if (!wheel.box) wheel.pointed = false;
}, { capture: true, passive: true });
// o: get() the window shown, set(a, b), draw(a, b), load(), reset(), zoomed(), base() seconds at rest, max() the longest window, data() is there anything to draw
function zoomable(box, o) {
  const P = { ...o, box }; PLOTS.set(box, P); let g = null, timer = 0; const pts = new Map(); let tap = { t: 0, x: 0, y: 0 }, mute = false;
  const back = h("button", { type: "button", class: "zreset", onclick: () => P.home() });
  const bar = h("div", { class: "zbar" }, h("span", {}), back, o.big ? h("button", { type: "button", class: "xp", "data-x": o.big, "aria-label": T("Відкрити великий графік"), title: T("На весь екран"), html: gi("fullscreen") }) : null);
  box.after(bar); box.tabIndex = 0; box.setAttribute("role", "group"); box.setAttribute("aria-label", T`${o.name}. Стрілки — раніше чи пізніше, плюс і мінус — масштаб, Home — початковий вигляд`);
  const HINT = HOVER.matches ? T("Колесо — масштаб") : T("Два пальці — масштаб і зсув");
  P.bar = () => { const z = P.zoomed(), [a, b] = P.get(); bar.firstChild.textContent = z && !o.quiet ? spanTxt(a, b) : o.hint === false ? "" : HINT + (o.hint || ""); back.textContent = backTxt(P.base()); back.hidden = !z; bar.classList.toggle("on", z && !o.quiet); };
  P.go = (a, b, ms = 500) => {
    if (!P.data()) return;
    const n = Date.now() / 1000, mx = P.max(); let len = b - a; if (!(len > 0)) return;
    if (len < Z_MIN || len > mx) { const c = (a + b) / 2; len = Math.max(Z_MIN, Math.min(mx, len)); a = c - len / 2; b = c + len / 2; }
    if (b > n) { b = n; a = b - len; }
    P.set(a, b); hideTip(); P.draw(...P.get()); P.bar(); P.later(ms);
  };
  P.later = (ms) => { clearTimeout(timer); timer = setTimeout(() => P.load(), ms); };
  P.home = () => { clearTimeout(timer); hideTip(); P.reset(); P.bar(); };
  P.zoom = (k, at) => { const [a, b] = P.get(), len = Math.max(Z_MIN, Math.min(P.max(), (b - a) * k)), c = a + (b - a) * at; P.go(c - len * at, c - len * at + len); };
  const frac = (x, m) => ((x - m.left) / m.width * m.W - m.L) / (m.W - m.L - m.R), of = (svg) => { const r = svg.getBoundingClientRect(); return { ...svg.ax, left: r.left, width: r.width }; };
  const zone = (e) => { const v = e.target.closest?.("svg.tipzone"); return v?.ax && P.data() ? v : null; }, c01 = (v) => Math.max(0, Math.min(1, v));
  const later = (fn) => { if (!g.raf) g.raf = requestAnimationFrame(() => { if (!g) return; g.raf = 0; fn(); }); };
  box.addEventListener("wheel", (e) => {
    const v = zone(e); if (!v || (!e.ctrlKey && wheel.box !== box)) return;
    const u = e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1, dx = e.deltaX * u, dy = e.deltaY * u, [a, b] = P.get();
    if (Math.abs(dx) > Math.abs(dy)) { e.preventDefault(); wheel.used = true; const d = (dx / v.getBoundingClientRect().width) * (b - a); return P.go(a + d, b + d); }
    // nothing left to zoom out: the wheel scrolls the page, unless this very turn has just been zooming
    if (dy > 0 && b - a >= P.max() * 0.995 && !e.ctrlKey) { if (wheel.used) e.preventDefault(); else wheel.box = null; return; }
    e.preventDefault(); if (!dy) return; wheel.used = true;
    P.zoom(Math.exp(Math.max(-0.5, Math.min(0.5, dy * (e.ctrlKey ? 0.01 : 0.0022)))), c01(frac(e.clientX, of(v))));
  }, { passive: false });
  box.addEventListener("pointerdown", (e) => {
    const v = zone(e); if (!v) return;
    if (e.pointerType !== "touch") { if (e.button) return; const m = of(v), f = frac(e.clientX, m); g = { mouse: e.pointerId, axis: e.target.classList.contains("axz"), m, f, w: P.get(), x: e.clientX, moved: false }; return; }
    if (!pts.size) mute = false;
    pts.set(e.pointerId, e.clientX);
    if (pts.size === 1) { const n = performance.now(); if (n - tap.t < 320 && Math.hypot(e.clientX - tap.x, e.clientY - tap.y) < 30) { tap.t = 0; e.stopPropagation(); if (P.zoomed()) P.home(); } else tap = { t: n, x: e.clientX, y: e.clientY }; return; }
    if (pts.size !== 2) return;
    // both fingers now belong to the box: the chart under them is redrawn while they move
    mute = true; tap.t = 0; e.stopPropagation(); hideTip(); for (const id of pts.keys()) try { box.setPointerCapture(id); } catch {}
    const m = of(v), [a, b] = P.get(); g = { ids: [...pts.keys()], m, t: [...pts.values()].map((x) => a + (b - a) * frac(x, m)), raf: 0 };
  }, true);
  box.addEventListener("pointermove", (e) => {
    if (mute) e.stopPropagation();
    if (pts.has(e.pointerId)) pts.set(e.pointerId, e.clientX);
    if (!g) return;
    if (g.mouse != null) {
      if (e.pointerId !== g.mouse) return;
      if (!g.moved) { if (Math.abs(e.clientX - g.x) < 4) return; g.moved = true; try { box.setPointerCapture(g.mouse); } catch {} box.classList.add(g.axis ? "stretch" : "drag"); hideTip(); }
      e.stopPropagation(); g.now = e.clientX;
      return later(() => { const [a, b] = g.w, len = b - a, f = frac(g.now, g.m), t = a + len * g.f;
        if (!g.axis) P.go(a - (f - g.f) * len, b - (f - g.f) * len);
        else if (g.f <= 0.7) P.go(b - (b - t) / Math.max(0.03, 1 - f), b); else P.go(a, a + (t - a) / Math.max(0.03, f)); });      // the far edge stays, the grabbed moment follows the pointer
    }
    e.stopPropagation();
    later(() => { const [fa, fb] = g.ids.map((id) => frac(pts.get(id) ?? 0, g.m)); if (Math.abs(fb - fa) < 0.06) return; const len = (g.t[1] - g.t[0]) / (fb - fa); if (len > 0) P.go(g.t[0] - fa * len, g.t[0] - fa * len + len); });
  }, true);
  const up = (e) => { const had = pts.delete(e.pointerId); if (!g) return;
    if (g.mouse === e.pointerId || (had && g.ids)) { cancelAnimationFrame(g.raf); box.classList.remove("drag", "stretch"); g = null; if (had) pts.clear(); } };
  box.addEventListener("pointerup", up, true); box.addEventListener("pointercancel", up, true);
  // a pinch must not turn into a scroll of the page half-way
  for (const t of ["touchstart", "touchmove"]) box.addEventListener(t, (e) => { if (e.touches.length > 1 && e.cancelable && e.target.closest?.("svg.tipzone")) e.preventDefault(); }, { passive: false });
  box.addEventListener("dblclick", (e) => { if (zone(e) && P.zoomed()) P.home(); });
  box.addEventListener("keydown", (e) => {
    if (e.target !== box || e.ctrlKey || e.altKey || e.metaKey || !P.data()) return;
    const [a, b] = P.get(), d = (b - a) * 0.15, act = { ArrowLeft: () => P.go(a - d, b - d), ArrowRight: () => P.go(a + d, b + d), "+": () => P.zoom(0.7, 0.5), "=": () => P.zoom(0.7, 0.5), "-": () => P.zoom(1 / 0.7, 0.5), Home: () => P.home() }[e.key];
    if (act) { e.preventDefault(); act(); }
  });
  P.bar(); return P;
}
// A chart standing on a page: the picture at rest is refreshed by its own page; here live the zoomed window and the finer data for it.
// o: name, base(), rest() the data at rest {t0, t1, step, …}, fetch(a, b, points) more of the same, paint(data, a, b)
function inlinePlot(sel, o) {
  const box = $(sel); let win = null, fine = null, wide = null; const key = "z" + sel;
  const covers = (d, a, b) => d && d.t0 <= a + 1 && d.t1 >= b - 60, best = (a, b) => [fine, o.rest(), wide].find((d) => covers(d, a, b)) || wide || fine || o.rest();
  const P = zoomable(box, { name: o.name, hint: o.hint, big: o.big, base: o.base, max: () => o.base(), data: () => Boolean(o.rest()),
    get: () => win || [o.rest()?.t0 ?? 0, o.rest()?.t1 ?? 1], zoomed: () => Boolean(win),
    set: (a, b) => { win = b - a >= o.base() * 0.995 && b >= Date.now() / 1000 - 90 ? null : [a, b]; },
    reset: () => { seqNext(key); box.classList.remove("busy"); win = fine = wide = null; P.draw(...P.get()); },
    draw: (a, b) => { if (o.rest()) o.paint(win ? best(a, b) : o.rest(), a, b, Boolean(win)); },
    load: async () => {
      if (!win || !box.clientWidth) return;
      const [a, b] = win, len = b - a, have = best(a, b); if (covers(have, a, b) && have.step <= Math.max(12, len / 260)) return;      // fine enough already
      const my = seqNext(key); box.classList.add("busy");
      try { const d = await o.fetch(a - len * 0.3, Math.min(Date.now() / 1000, b + len * 0.3), Math.min(900, Math.round(box.clientWidth * 1.3)));
        if (!seqIs(key, my)) return; fine = d; if (!wide || d.t1 - d.t0 > (wide.t1 - wide.t0) * 0.9) wide = d; if (win && box.clientWidth) P.draw(...win); } catch {}
      if (seqIs(key, my)) box.classList.remove("busy");
    } });
  P.redraw = () => { if (o.rest()) P.draw(...P.get()); };
  P.fresh = () => { if (!win) P.draw(...P.get()); P.bar(); };                       // new data at rest: a zoomed picture is left as it is
  P.other = () => { fine = wide = null; seqNext(key); box.classList.remove("busy"); if (o.rest()) P.draw(...P.get()); if (win) P.later(200); P.bar(); };   // the same window of another quantity
  return P;
}
// round times under a chart; midnight is named by its date
function timeAxis(svg, t0, t1, x, y, W, few) {
  const len = t1 - t0, want = few ? 3 : W < 500 ? 4 : 7, st = [60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 14400, 21600, 43200, 86400, 172800].find((q) => len / q <= want + 0.2) || 604800, right = x(t1), left = x(t0);
  let last = -1e9;
  for (let d = dayStart(t0), i = 0; d < t1 && i < 40; d = dayStart(d + 90000), i++) {
    if (st > 86400 && Math.round(d / 86400) % Math.round(st / 86400)) continue;
    const next = dayStart(d + 90000); for (let t = d; t < next - st / 2 || t === d; t += st) {
      if (t < t0 || t > t1) continue; const px = x(t), mid = t === d;
      if (px - last < 34) continue; last = px;
      svg.append(s("text", { x: Math.max(left, Math.min(right, px)), y: y + 15, class: "tick" + (mid && len > 90000 ? " day" : ""), "text-anchor": px - left < 20 ? "start" : right - px < 20 ? "end" : "middle" }, mid && len > 90000 ? new Date(t * 1000).toLocaleDateString(LOCALE, { day: "2-digit", month: "2-digit" }) : hm(t)));
      if (st >= 86400) break;
    }
  }
}
function clipBox(svg, id, x, y, width, height) { const d = s("defs"), c = s("clipPath", { id }); c.append(s("rect", { x, y, width, height })); d.append(c); svg.append(d); return d; }
// the strip with the times: grab it to stretch the scale
const axisGrip = (svg) => { const { W, H, L, R, B } = svg.ax; return s("rect", { class: "axz", x: L, y: H - B, width: W - L - R, height: B }); };

const netPlot = inlinePlot("#netChart", { name: T("Графік мережі по фазах"), big: "net", base: () => 86400, rest: () => NETD[netMode], fetch: (a, b, n) => fetchNet(netMode, a, b, n), paint: paintNet });
const pwPlot = inlinePlot("#pwChart", { name: T("Графік потужності"), big: "power", base: () => pwRange, rest: () => PWD, fetch: fetchPw, paint: (D, a, b) => { const box = $("#pwChart"); if (box.clientWidth) drawLanes(box, cropHist(D.hist, a, b), a, b, D.evs, { H: lanesH(), w: box.clientWidth }); } });
// the big chart: its window is range and chartAt, kept also by the period buttons and by links from the events
function setWindow(t0, t1) { const now = Date.now() / 1000; range = t1 - t0; chartAt = now - t1 < Math.max(20, range / 200) ? null : (t0 + t1) / 2; }
const histPlot = zoomable($("#chartBox"), { name: T("Великий графік"), quiet: true, base: () => baseRange, max: () => Z_MAX, get: () => winOf(), data: () => Boolean(LAST), draw: drawCharts,
  zoomed: () => Boolean(chartAt) || range !== baseRange, set: (a, b) => { seqNext("charts"); $("#chartBox").classList.remove("busy"); setWindow(a, b); },     // an older request must not land on the new window
  load: () => { if (VIEW === "charts") { setupCharts(); loadCharts(); } }, reset: () => { chartAt = null; range = baseRange; if (LAST) drawCharts(...winOf()); setupCharts(); loadCharts(); } });
$("#zoom").addEventListener("click", (e) => {
  const z = e.target.closest("button")?.dataset.z; if (!z) return;
  if (z === "full") return setFull(!FULL);
  const [a, b] = winOf(), d = (b - a) / 2;
  if (z === "in") histPlot.zoom(0.5, chartAt ? 0.5 : 1); else if (z === "out") histPlot.zoom(2, chartAt ? 0.5 : 1); else if (z === "back") histPlot.go(a - d, b - d); else histPlot.go(a + d, b + d);
});
// full screen, turned sideways where the phone allows it; the tooltip must live inside the full-screen element
async function setFull(on) {
  const st = $("#stage");
  if (on) {
    try { await st.requestFullscreen({ navigationUI: "hide" }); try { await screen.orientation.lock("landscape"); } catch {} } catch {}
  } else if (document.fullscreenElement) { try { await document.exitFullscreen(); } catch {} }
  applyFull(on);
}
function applyFull(on) {
  if (FULL === on) return;
  FULL = on; hideTip();
  const st = $("#stage"); st.classList.toggle("full", on); document.documentElement.classList.toggle("noscroll", on);
  (on ? st : document.body).append($("#tip"));
  $("#zFull").setAttribute("aria-label", on ? T("Закрити повний екран") : T("На весь екран"));
  $("#zFull path").setAttribute("d", on ? "M6 6l12 12M18 6 6 18" : "M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5");
  if (!on) try { screen.orientation.unlock(); } catch {}
  const again = () => { if (VIEW === "charts") drawCharts(...winOf()); };
  again(); setTimeout(again, 350);                      // once more after the screen has turned
}
document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) applyFull(false); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && FULL) setFull(false); });
// "enlarge" on the start page: the same chart, full screen
document.addEventListener("click", (e) => {
  const x = e.target.closest?.(".xp")?.dataset.x; if (!x) return;
  custom = null; chartAt = null;
  if (x === "power") { preset = "Потужність"; range = baseRange = pwRange; } else { preset = NET[netMode].preset; range = baseRange = 86400; }
  const P = x === "power" ? pwPlot : netPlot; if (P.zoomed()) setWindow(...P.get());      // the same moment, bigger
  LAST = null; $("#chartBox").replaceChildren(); show("charts"); setFull(true);
});
const fmtSeries = (key, isPw) => { const f = FIELDS[key], u = f?.unit || "", uu = unitUk(u); return (v) => (isPw || u === "W" || /^pl_/.test(key) ? pw(v) : /^amp_/.test(key) ? ampTxt(v) : nf(v, decs(f)) + (uu ? " " + uu : "")); };
// the same chart as a table (at most 48 rows, averages), built only while it is open
let CHT = null;
function fillTable() {
  if (!CHT || !$("#chTable").open) return;
  const { srs, hist, isPw, t0, t1 } = CHT, N = 48, w = (t1 - t0) / N, rows = new Map();
  srs.forEach((sr, i) => { for (const p of seriesData(hist, keysOf(sr))) { const b = Math.min(N - 1, Math.floor((p[0] - t0) / w)); if (!rows.has(b)) rows.set(b, srs.map(() => [0, 0])); const c = rows.get(b)[i]; c[0] += p[1]; c[1]++; } });
  const fm = srs.map((sr) => fmtSeries(keysOf(sr)[0], isPw)), day = t1 - t0 > 86400;
  const tm = (t) => new Date(t * 1000).toLocaleString(LOCALE, { ...(day ? { day: "2-digit", month: "2-digit" } : {}), hour: "2-digit", minute: "2-digit" });
  $("#chTableBody").replaceChildren(h("table", {}, h("thead", {}, h("tr", {}, h("th", { scope: "col" }, T("Час")), ...srs.map((sr) => h("th", { scope: "col" }, sr[1])))),
    h("tbody", {}, ...[...rows.entries()].sort((a, b) => b[0] - a[0]).map(([b, c]) => h("tr", {}, h("th", { scope: "row" }, tm(t0 + b * w)), ...c.map((x, i) => h("td", {}, x[1] ? nb(fm[i](x[0] / x[1])) : "—")))))));
}
$("#chTable").addEventListener("toggle", fillTable);
// figures for the chosen period, a row per line of the chart
function renderCStats(srs, hist, isPw) {
  let note = false;
  const rows = srs.map(([k, l, c]) => {
    const keys = Array.isArray(k) ? k : [k], d = seriesData(hist, keys);
    if (!d.length) return null;
    const fm = fmtSeries(keys[0], isPw);
    let mn = Infinity, mx = -Infinity, sum = 0;
    // outages don't count into the minimum and the average of a voltage or a frequency
    const dead = deadBelow(keys[0]), up = d.filter((p) => p[1] >= dead), use = dead && up.length ? up : d; note ||= use !== d && use.length < d.length;
    for (const p of use) { mn = Math.min(mn, p[2] >= dead || use === d ? p[2] : p[1]); mx = Math.max(mx, p[3]); sum += p[1]; }
    return mxRow(isPh(l) ? [mark(l, c)] : [mark(l, c), l], [d[d.length - 1][1], mn, sum / use.length, mx].map((v) => h("td", {}, ...q(fm(v)))));
  }).filter(Boolean);
  $("#cstats").replaceChildren(...(rows.length ? [mxTable([chartAt ? T("у кінці") : T("зараз"), T("мін"), T("середнє"), T("макс")], rows)] : []), ...(note ? [h("p", { class: "hint" }, T("Мінімум і середнє — без урахування відключень."))] : []));
}
// event marks under a chart: one rule for every chart (ends of things — "ok", "back", "off" — are not marked)
const EV_TICK = { grid: "var(--bad)", gridcode: "var(--warn)", phase: "var(--warn)", backup: "var(--eps)", fault: "var(--bad)", warning: "var(--warn)", mode: "var(--mut)", link: "var(--mut)", setting: "var(--acc)" };
const tickColor = (e) => (e.data?.state === "off" || /_(ok|back|off|online)$/.test(e.code || "") ? null : EV_TICK[e.kind] || null);
function evTicks(svg, evs, t0, t1, x, y) {   // y: the foot of the picture
  for (const e of evs) { const c = tickColor(e); if (c && e.t >= t0 && e.t <= t1) svg.append(s("rect", { x: x(e.t) - 1, y: y - 8, width: 2, height: 8, rx: 1, fill: c })); }
}
// only what falls into the window: while zooming, the loaded data is redrawn at once and the finer data comes after
// (with a neighbour on each side, so that the lines run to the very edge; `pad` false: strictly the window, for the figures)
function cropHist(hist, t0, t1, pad = true) {
  const series = {}; for (const [k, d] of Object.entries(hist.series)) { let i = 0, j = d.length; while (i < j && d[i][0] < t0) i++; while (j > i && d[j - 1][0] > t1) j--; series[k] = d.slice(pad ? Math.max(0, i - 1) : i, pad ? j + 1 : j); }
  return { ...hist, series };
}
// combine one or more history keys into one series of [t, avg, min, max]
function seriesData(hist, keys) {
  if (keys.length === 1) return hist.series[keys[0]] || [];
  const m = new Map();
  for (const k of keys) for (const p of hist.series[k] || []) {
    const q = m.get(p[0]); if (q) { q[1] += p[1]; q[2] += p[2]; q[3] += p[3]; } else m.set(p[0], [...p]);
  }
  return [...m.values()].sort((a, b) => a[0] - b[0]);
}
// readings below this mean "no supply", not a low value
const deadBelow = (k) => (/^(grid|eps)_v_[rst]$/.test(k) ? 150 : /^(grid|eps)_hz$/.test(k) ? 40 : 0);
let gid = 0;
function zoneTip(Z, t) {
  if (!Z) return "";
  const at = (l) => l.find(([a, b]) => t >= a && t <= b), g = at(Z.grid), p = at(Z.ph), d = at(Z.gap), line = (n, z) => `<div><b>${n}</b> <span class="m">${hm(z[0])}–${hm(z[1])}, ${durS(z[1] - z[0])}</span></div>`;
  return g ? line(T("Мережі немає"), g) : p ? line(T`Немає фази ${p[2]}`, p) : d ? line(T("Немає даних"), d) : "";
}
function chart(srs, hist, unit, t0, t1, evs, o = {}) {
  o = { H: 230, zoomed: false, band: true, zero: false, yTicks: 4, xTicks: null, card: true, legend: true, fmt: null, fixed: null, zones: null, ticks: null, ...o };
  const box = o.card ? $("#chartBox") : null;
  const W = Math.max(260, Math.min(1400, o.w || ((box || $("main")).clientWidth || innerWidth) - 0));
  const H = o.H, L = 0, TOP = 8, B = 22;
  const mains = srs.every((sr) => /^grid_v_/.test(keysOf(sr)[0])), amps = srs.every((sr) => /^amp_/.test(keysOf(sr)[0])), Z = o.zones;
  const data = srs.map((sr) => { const d = seriesData(hist, keysOf(sr)); const out = (p) => Z.grid.some(([a, b]) => p[0] >= a && p[0] <= b); return mains ? d.map((p) => (Z && out(p) ? [p[0], 0, 0, 0] : supply(p))) : amps && Z ? d.filter((p) => !out(p)) : d; });
  let lo = Infinity, hi = -Infinity, cut = false;
  // voltage and frequency: an outage (0 V, 0 Hz) would squash 185–240 V into a flat line, so it runs along the bottom edge instead
  const dead = Math.min(...srs.map((sr) => deadBelow(keysOf(sr)[0]))), volt = dead > 0 && (mains && Z) || dead > 0 && data.some((d) => d.some((p) => p[1] >= dead));
  for (const d of data) for (const p of d) for (const v of o.band ? [p[2], p[3]] : [p[1]]) {
    if (volt && v < dead) { cut = true; continue; }
    lo = Math.min(lo, v); hi = Math.max(hi, v);
  }
  if (Z?.grid.length && !Number.isFinite(lo) && (mains || amps)) [lo, hi] = mains ? [LIM().low, 240] : [0, 10];   // no grid all the time is a picture too
  // The line below which the inverter leaves the grid is always in sight. An upper limit is drawn once the readings come near it;
  // while they are far it is only named, or it would press the lines flat.
  const lims = !Number.isFinite(lo) ? [] : mains ? [{ v: LIM().low, t: T`${nf(LIM().low)} В, межа підключення`, low: true }, { v: LIM().high, t: T`${nf(LIM().high)} В, верхня межа`, near: 0.96 }]
    : amps && STATE?.breaker_a ? [{ v: STATE.breaker_a, t: T`${nf(STATE.breaker_a)} А, автомат`, near: 0.5 }] : [];
  for (const l of lims) { l.on = l.low ? !o.zoomed || lo < l.v + 8 : hi >= l.v * l.near; if (l.on) { lo = Math.min(lo, l.near ? lo : l.v - 2); hi = Math.max(hi, l.v * (l.near ? 1.01 : 1)); } }
  const uu = unitUk(unit), fmtV = (v, k) => (o.fmt ? o.fmt(v) : nf(v, decs(FIELDS[k])) + (uu ? " " + esc(uu) : ""));
  const wrap = h("div", { class: "chart" });
  if (o.legend) wrap.append(o.card ? h("h3", {}, uu, ...srs.map(([, l, c]) => h("span", { class: "lg-i" }, mark(l, c), isPh(l) ? null : l)))
    : h("div", { class: "legend" }, ...srs.map(([, l, c]) => h("span", {}, mark(l, c), isPh(l) ? null : l))));
  if (!Number.isFinite(lo)) { wrap.append(h("div", { class: "empty" }, T("Немає даних за цей період"))); return wrap; }
  if (o.fixed) [lo, hi] = o.fixed;
  else {
    if (o.zero) lo = Math.min(0, lo);
    if (hi - lo < 1e-9) { hi += 1; lo = lo > 0 ? Math.max(0, lo - 1) : lo - 1; }
  }
  const raw = (hi - lo) / o.yTicks, mag = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 2.5, 5, 10].find((m) => m * mag >= raw * 0.999) * mag;
  if (!o.fixed) { lo = Math.floor(lo / step + 1e-6) * step; hi = Math.ceil(hi / step - 1e-6) * step; }
  let sd = 0; while (sd < 4 && Math.abs(step * 10 ** sd - Math.round(step * 10 ** sd)) > 1e-6) sd++;
  const has = (l) => l.some(([a, b]) => b > t0 && a < t1), names = Z ? [...new Set(Z.ph.filter((z) => has([z])).map((z) => z[2]))] : [];
  const notes = [...(Z && has(Z.grid) ? [h("span", {}, h("i", { class: "z-off" }), T("мережі не було"))] : []), ...(names.length ? [h("span", {}, h("i", { class: "z-ph" }), T`немає фази ${names.join(", ")}`)] : []),
    ...(Z && has(Z.gap) ? [h("span", {}, h("i", { class: "z-gap" }), T("немає даних"))] : []), ...lims.filter((l) => l.on).map((l) => h("span", {}, h("i", { class: "nlim" }), nb(l.t))), ...lims.filter((l) => !l.on && !o.ticks && !(l.low && o.zoomed && lims[1] && !lims[1].on)).map((l) => h("span", { class: "note" }, nb(mains ? T`допустимо ${nf(LIM().low)}–${nf(LIM().high)} В` : T`${l.t} — вище графіка`))),
    ...(o.ticks && evs.some((e) => e.code === "backup_on" && e.t >= t0) ? [h("span", {}, h("i", { class: "z-sw" }), T("перехід на резерв"))] : [])];
  if (cut && !(mains && Z)) wrap.append(h("div", { class: "legend" }, h("span", { class: "note" }, T("лінія на нижньому краї — напруги немає"))));
  const labOf = (v) => (o.fmt && Math.abs(v) >= 1000 ? nf(v / 1000, step % 1000 ? 1 : 0) + T("к") : nf(v, o.fmt === pw ? 0 : sd)), R = Math.max(32, 9 + 6.6 * Math.max(labOf(lo).length, labOf(hi).length));
  const x = (t) => L + ((t - t0) / (t1 - t0)) * (W - L - R), y = (v) => TOP + (1 - (Math.max(v, lo) - lo) / (hi - lo)) * (H - TOP - B);
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, class: "tipzone", role: "img", "aria-label": T`Графік: ${srs.map((sr) => sr[1]).join(", ")}${uu ? ", " + uu : ""}` });
  const cid = "g" + ++gid; svg.ax = { W, H, L, R, B }; const defs = clipBox(svg, cid, L, 0, W - L - R, H - B + 3), ink = s("g", { "clip-path": `url(#${cid})` });
  for (let i = 0, k = Math.round((hi - lo) / step); i <= k; i++) {
    const v = lo + i * step, yy = y(v);
    svg.append(s("line", { x1: L, x2: W - R, y1: yy, y2: yy, class: "axis" + (o.zero && Math.abs(v) < step / 1e3 ? " zero" : "") }));
    svg.append(s("text", { x: W, y: yy + 4, class: "tick", "text-anchor": "end" }, labOf(v)));
  }
  if (Z) {
    const id = "g" + ++gid, hatch = s("pattern", { id, width: 7, height: 7, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" });
    hatch.append(s("rect", { width: 2, height: 7, class: "hatch" })); defs.append(hatch);
    const zone = ([a, b, p], cls, fill) => { a = Math.max(a, t0); b = Math.min(b, t1); if (b <= a) return; const w = Math.max(2, x(b) - x(a));
      svg.append(s("rect", { x: x(a), y: TOP, width: w, height: H - TOP - B, class: cls, ...(fill ? { fill } : {}) })); if (p && w >= 12) svg.append(s("text", { x: x(a) + w / 2, y: TOP + 13, class: "endtag", "text-anchor": "middle" }, p)); };
    for (const z of Z.gap) zone(z, "z-gap", `url(#${id})`); for (const z of Z.grid) zone(z, "z-off"); for (const z of Z.ph) zone(z, "z-ph");
  }
  for (const l of lims) if (l.on) svg.append(s("line", { x1: L, x2: W - R, y1: y(l.v), y2: y(l.v), class: "limit" }));
  timeAxis(svg, t0, t1, x, H - B, W, o.xTicks); svg.append(ink);
  const gap = Math.max(hist.step * (Z ? 1.9 : 3), 90);
  srs.forEach(([, , c], i) => {
    const d = data[i]; if (!d.length) return;
    let band = "", line = "", prev = null, seg = [];
    const singles = [];
    const flush = () => {
      if (!seg.length) return;
      if (seg.length === 1) singles.push(seg[0]);         // a lone reading between gaps: draw it as a dot
      if (o.band) band += "M" + seg.map((p) => `${x(p[0])},${y(p[3])}`).join("L") + "L" + [...seg].reverse().map((p) => `${x(p[0])},${y(p[2])}`).join("L") + "Z";
      seg = [];
    };
    for (const p of d) {
      if (mains && Z && p[1] < dead) { flush(); prev = null; continue; }   // no voltage: the shaded background says it, the line stops
      const g = prev && p[0] - prev[0] > gap;
      if (g) flush();
      line += (prev && !g ? "L" : "M") + `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`;
      seg.push(p); prev = p;
    }
    flush();
    if (o.band) ink.append(s("path", { d: band, fill: c, "fill-opacity": 0.14, stroke: "none" }));
    ink.append(s("path", { d: line, fill: "none", stroke: c, "stroke-width": 1.8, "stroke-linejoin": "round", "stroke-linecap": "round" }));
    for (const p of singles) ink.append(s("circle", { cx: x(p[0]), cy: y(p[1]), r: 2.5, fill: c }));
  });
  evTicks(svg, o.ticks ? evs.filter((e) => o.ticks.includes(e.kind)) : evs, t0, t1, x, H - B);
  const cur = s("line", { y1: TOP, y2: H - B, class: "cursor", visibility: "hidden" }); svg.append(cur);
  const dots = srs.map(([, , c]) => s("circle", { r: 4, fill: c, stroke: "var(--card)", "stroke-width": 2, visibility: "hidden" }));
  svg.append(...dots, axisGrip(svg));
  const hide = () => { $("#tip").hidden = true; cur.setAttribute("visibility", "hidden"); dots.forEach((d) => d.setAttribute("visibility", "hidden")); };
  const move = (ev) => {
    const r = svg.getBoundingClientRect(), px = ((ev.clientX - r.left) / r.width) * W;
    if (px < L || px > W - R) return hideTip();
    const t = t0 + ((px - L) / (W - L - R)) * (t1 - t0);
    cur.setAttribute("x1", px); cur.setAttribute("x2", px); cur.setAttribute("visibility", "visible");
    const lines = srs.map(([, l, c], i) => {
      const nm = isPh(l) ? pb(l) + " " : `<i style="background:${c}"></i>${esc(l)}: `;
      let b = null; for (const p of data[i]) if (!b || Math.abs(p[0] - t) < Math.abs(b[0] - t)) b = p;
      if (!b || Math.abs(b[0] - t) > gap) { dots[i].setAttribute("visibility", "hidden"); return T`${nm}<span class="m">немає даних</span>`; }
      if (mains && b[3] < 50) { dots[i].setAttribute("visibility", "hidden"); return T`${nm}<b>немає</b>`; }
      dots[i].setAttribute("cx", x(b[0])); dots[i].setAttribute("cy", y(b[1])); dots[i].setAttribute("visibility", b[0] >= t0 && b[0] <= t1 ? "visible" : "hidden");
      const k = keysOf(srs[i])[0];
      return `${nm}<b>${fmtV(b[1], k)}</b>` + (o.band ? ` <span class="m">${fmtV(b[2], k)}…${fmtV(b[3], k)}</span>` : "");
    });
    const near = evs.filter((e) => Math.abs(e.t - t) < (t1 - t0) / 60).slice(0, 3).map((e) => `<div class="m">${hm(e.t)} ${esc(commas(e.text))}</div>`);
    placeTip(ev, r, `<div class="m">${dt(t)}</div>${zoneTip(Z, t)}${lines.join("<br>")}${near.join("")}`, hide);
  };
  svg.addEventListener("pointermove", move); svg.addEventListener("pointerdown", move);
  svg.addEventListener("pointerleave", onLeave(hideTip));
  wrap.append(svg); if (notes.length) wrap.append(h("div", { class: "legend nt" }, ...notes));
  return wrap;
}

// ---------- events ----------
const EV_FILTERS = [[T("Усі"), null], [T("Мережа"), "grid,phase,backup,current,gridcode"], [T("Аварії"), "fault,warning,bms"], [T("Режим"), "mode"], [T("Налаштування"), "setting,auto"], [T("Зв'язок"), "link,system,info"], [T("Батарея"), "soc"]];
const SEV = { fault: [T("Аварія"), "bad"], warn: [T("Попередження"), "warn"], grid: [T("Мережа"), "grid"] };
let evFilter = null, evExtended = false, CODES = {}, lastEv = 0, lastAl = 0;
api("/api/codes").then((r) => { for (const c of r.codes) CODES[c.code] = c; if (VIEW === "alarms") { renderRef(); loadAlarms(); } if (STATE) render(); }).catch(() => {});
// a clickable non-button element: reachable and usable from the keyboard too
function clickable(el, fn) { el.onclick = fn; el.tabIndex = 0; el.setAttribute("role", "button"); return el; }
document.addEventListener("keydown", (e) => { if ((e.key === "Enter" || e.key === " ") && e.target.getAttribute?.("role") === "button" && e.target.tagName !== "BUTTON") { e.preventDefault(); e.target.dispatchEvent(new MouseEvent("click", { bubbles: true })); } });
const codeOf = (e) => (/^[EW]\d{3}$/.test(e.code || "") ? CODES[e.code] : null);

async function loadEvents(previous = null) {
  lastEv = Date.now();
  if (!previous) {
    evExtended = false;
    $("#evFilters").replaceChildren(...EV_FILTERS.map(([l, k]) => h("button", { class: "chip" + (k === evFilter ? " on" : ""), type: "button", "aria-pressed": String(k === evFilter), onclick: () => { evFilter = k; loadEvents(); } }, l)));
    loadEvSum().catch(() => {});
  }
  const list = $("#evList"), my = seqNext("events");
  const to = Date.now() / 1000, query = previous?.query ?? { from: to - 30 * 86400, to, kinds: evFilter || "" };
  const size = previous ? 300 : 120;
  try {
    const got = await eventPage(query, size + 1, previous?.rows.at(-1));
    if (!seqIs("events", my)) return;
    if (previous) evExtended = true;
    const evs = (previous?.rows || []).concat(got.slice(0, size));
    if (!evs.length) { list.replaceChildren(h("div", { class: "empty" }, T("Подій немає"))); return; }
    const row = (e) => {
      const c = codeOf(e), on = e.data?.state !== "off";
      return clickable(h("div", { class: `ev k-${e.kind}` + (on ? "" : " off") },
        h("time", {}, new Date(e.t * 1000).toLocaleTimeString(LOCALE)), h("i", { class: "d" }),
        h("div", { class: "t" }, c && !on ? T`${c.code} ${c.title} — знято` : commas(e.text), c && on ? h("small", {}, c.meaning) : null)), () => openChartAt(e));
    };
    const days = evs.map((e) => new Date(e.t * 1000).toLocaleDateString(LOCALE, { weekday: "long", day: "numeric", month: "long" }));
    let day = "", card = null; const out = [];
    for (let i = 0; i < evs.length;) {
      const e = evs[i], d = days[i];
      if (d !== day) { out.push(h("div", { class: "day" }, d)); card = h("div", { class: "evs" }); out.push(card); day = d; }
      // a burst of dongle drop-outs folds into one line, so the rest of the day stays readable
      let j = i; while (j < evs.length && evs[j].kind === "link" && days[j] === d) j++;
      if (j - i >= 4) {
        const run = evs.slice(i, j), lost = run.filter((x) => x.code === "link_error").length || Math.ceil(run.length / 2);
        card.append(h("details", { class: "ev-run" },
          h("summary", { class: "ev k-link" }, h("time", {}, new Date(e.t * 1000).toLocaleTimeString(LOCALE)), h("i", { class: "d" }),
            h("div", { class: "t" }, T`Зв'язок з донглом переривався ${lost} ${pl(lost, T("раз"), T("рази"), T("разів"))}`,
              h("small", {}, T`з ${hm(run[run.length - 1].t)} · ${run.length} ${pl(run.length, T("подія"), T("події"), T("подій"))} · розгорнути`))),
          ...run.map(row)));
        i = j; continue;
      }
      card.append(row(e)); i++;
    }
    if (got.length > size) {
      const more = h("button", { class: "chip more-ev", type: "button", onclick: async () => {
        if (query.kinds !== (evFilter || "")) return;
        more.disabled = true;
        try { await loadEvents({ query, rows: evs }); } finally { more.disabled = false; }
      } }, T("Показати старіші події"));
      out.push(more);
    }
    list.replaceChildren(...out);
  } catch {
    if (!seqIs("events", my)) return;
    const error = h("div", { class: "empty ev-error", role: "status" }, T("Не вдалося завантажити події"));
    if (previous) {
      list.querySelector(".ev-error")?.remove();
      list.append(error);
    } else list.replaceChildren(error);
  }
}
// 30 days at a glance: how many events of each kind, today and per day; a row sets the journal filter
const EV_CAT = [[T("Мережа"), "grid,phase,backup,current,gridcode", "var(--eps)", "grid,phase,backup,current,gridcode"], [T("Аварії"), "fault,warning,bms", "var(--bad)", "fault,warning,bms"],
  [T("Режим"), "mode", "var(--mode)", "mode"], [T("Налаштування"), "setting,auto", "var(--acc)", "setting,auto"], [T("Зв'язок"), "link,system,info", "var(--mut)", "link,system,info"], [T("Батарея"), "soc", "var(--bat)", "soc"]];
const EV_SUM_DAYS = 14;
let EVALL = null, EVALL_T = 0;
async function loadEvSum() {
  const to = Date.now() / 1000;
  if (!EVALL || EVALL.days.at(-1) !== dayStart(to) || Date.now() - EVALL_T > 60000) {
    const my = seqNext("event-summary");
    const days = Array.from({ length: EV_SUM_DAYS }, (_, i) => dayStart(to, EV_SUM_DAYS - 1 - i));
    const params = new URLSearchParams({ from: to - 30 * 86400, to, days: days.join(",") });
    const rows = await api("/api/events/summary?" + params);
    if (!seqIs("event-summary", my)) return;
    EVALL = { rows, days };
    EVALL_T = Date.now();
  }
  renderEvSum();
}
function renderEvSum() {
  if (!EVALL) return;
  const box = $("#evSum"), D = EV_SUM_DAYS;
  const cat = {}; EV_CAT.forEach(([, ks], i) => ks.split(",").forEach((k) => (cat[k] ??= i)));
  const all = EV_CAT.map(() => 0), today = EV_CAT.map(() => 0), per = Array.from({ length: D }, () => EV_CAT.map(() => 0));
  for (const { kind, day, count } of EVALL.rows) {
    const c = cat[kind]; if (c == null) continue;
    all[c] += count;
    if (day === D - 1) today[c] += count;
    if (day != null) per[day][c] += count;
  }
  const total = all.reduce((a, b) => a + b, 0), top = Math.max(1, ...all);
  const rows = EV_CAT.map(([l, , c, f], i) => clickable(h("div", { class: "es" + (evFilter === f ? " on" : ""), style: `--c:${c}` },
    h("i"), h("span", {}, l), h("b", {}, nf(today[i])), h("em", {}, nf(all[i])), h("u", { style: `width:${(all[i] / top) * 100}%` })),
    () => { evFilter = evFilter === f ? null : f; loadEvents(); }));
  // per-day stacked bars
  const W = Math.max(240, box.clientWidth || 320), H = 96, bw = W / D, mx = Math.max(1, ...per.map((d) => d.reduce((a, b) => a + b, 0)));
  const svg = s("svg", { viewBox: `0 0 ${W} ${H + 16}`, class: "es-bars", "aria-hidden": "true" });
  per.forEach((d, i) => {
    let y = H; const g = s("g");
    const day = new Date(EVALL.days[i] * 1000);
    g.append(s("title", {}, `${day.toLocaleDateString(LOCALE, { weekday: "short", day: "numeric", month: "short" })}: ` + EV_CAT.map(([l], c) => d[c] ? `${l} ${d[c]}` : "").filter(Boolean).join(", ")));
    d.forEach((v, c) => { if (!v) return; const hh = Math.max(1.5, (v / mx) * (H - 4)); y -= hh; g.append(s("rect", { x: i * bw + 2, y, width: bw - 4, height: hh, fill: EV_CAT[c][2], rx: 1.5 })); });
    if (i === 0 || i === D - 1 || i === D - 8) g.append(s("text", { x: i * bw + bw / 2, y: H + 13, class: "tick", "text-anchor": i === 0 ? "start" : i === D - 1 ? "end" : "middle" },
      i === D - 1 ? T("сьог.") : day.toLocaleDateString(LOCALE, { day: "numeric", month: "numeric" })));
    svg.append(g);
  });
  box.replaceChildren(h("div", { class: "sec-h" }, h("h2", {}, T("За 30 днів")), h("span", { class: "muted" }, `${nf(total)} ${pl(total, T("подія"), T("події"), T("подій"))}`)),
    h("div", { class: "es-head" }, h("span", {}), h("span", {}), h("span", {}, T("сьогодні")), h("span", {}, T("30 днів"))), ...rows,
    h("div", { class: "sub-h" }, T("По днях, 2 тижні")), svg,
    h("p", { class: "hint" }, T("Торкніться рядка, щоб лишити в журналі лише ці події.")));
}
function openChartAt(e) {
  preset = ["backup", "grid", "gridcode", "phase", "fault", "warning"].includes(e.kind) ? "Фази мережі" : e.kind === "soc" ? "Заряд батареї" : "Потужність";
  custom = null; range = 3600; chartAt = e.t; show("charts");
}

// One alarm, explained: what it is, what it means, what to do.
function alarmCard(c, extra) {
  const [sl, cls] = SEV[c.severity] || SEV.warn;
  return h("div", { class: "alarm " + cls },
    h("div", { class: "a-h" }, h("span", { class: "code" }, c.code), h("b", {}, c.title), h("span", { class: "sev" }, sl)),
    h("p", {}, c.meaning),
    h("p", { class: "do" }, h("span", {}, T("Що робити: ")), c.action),
    extra || null);
}
function activeSince(code, evs) {
  for (const e of evs) if (e.code === code) return e.data?.state !== "off" ? e.t : null;
  return null;
}
async function loadAlarms() {
  if (!STATE) return;                                   // without live data "no alarms" would be a guess
  lastAl = Date.now();
  const box = $("#evErrors"), my = seqNext("alarms");
  const t1 = Date.now() / 1000, t0 = t1 - 30 * 86400;
  let evs = [];
  try { evs = await api(`/api/events?from=${t0}&kinds=fault,warning,bms&limit=5000`); } catch { if (!box.querySelector(".sec") && seqIs("alarms", my)) box.replaceChildren(h("div", { class: "empty" }, T("Не вдалося завантажити історію аварій"))); return; }
  if (!seqIs("alarms", my)) return;
  // newest first from the API
  const active = (STATE?.alarms || []).filter((a) => codeInfo(a).severity !== "grid").map((a) => {
    const c = codeInfo(a);
    const since = activeSince(a.code, evs);
    return alarmCard(c, since ? h("p", { class: "since" }, T`Активне з ${dt(since)} · ${durS(t1 - since)}`) : null);
  });
  const swc = switchWarn();
  if (swc) { const d1 = STATE.switches.today; active.unshift(alarmCard(swc, h("p", { class: "since" }, T`Сьогодні ${d1} ${pl(d1, T("перемикання"), T("перемикання"), T("перемикань"))}`))); }
  const nowCard = h("article", { class: "sec" }, h("div", { class: "sec-h" }, h("h2", {}, T("Зараз")),
    h("span", { class: "muted" }, active.length ? `${active.length} ${pl(active.length, T("активне"), T("активні"), T("активних"))}` : "")),
    ...(active.length ? active : [h("div", { class: "ok-line" }, h("i"), T("Активних аварій і попереджень немає"))]),
    h("div", { class: "kv bms" }, h("div", {}, h("span", {}, T("Код аварії BMS")), h("b", {}, String(V("bms_fault") ?? "—"))),
      h("div", {}, h("span", {}, T("Код попередження BMS")), h("b", {}, String(V("bms_warning") ?? "—")))),
    h("p", { class: "hint" }, T("Коди BMS задає виробник батареї; 0 — без проблем.")));
  // history: pair on/off per code
  const asc = [...evs].sort(eventAscending), open = {}, by = {};
  for (const e of asc) {
    if (!/^[EW]\d{3}$/.test(e.code || "")) continue;
    const g = (by[e.code] ??= { code: e.code, list: [] });
    if (e.data?.state === "off") { if (open[e.code] != null) { g.list.push([open[e.code], e.t]); delete open[e.code]; } }
    else if (open[e.code] == null) open[e.code] = e.t;
  }
  for (const [code, t] of Object.entries(open)) by[code].list.push([t, null]);
  const groups = Object.values(by).filter((g) => g.list.length).sort((a, b) => b.list[b.list.length - 1][0] - a.list[a.list.length - 1][0]);
  const hist = h("article", { class: "sec" }, h("div", { class: "sec-h" }, h("h2", {}, T("За 30 днів")), h("span", { class: "muted" }, groups.length ? (() => { const k = groups.reduce((a, g) => a + g.list.length, 0); return `${k} ${pl(k, T("випадок"), T("випадки"), T("випадків"))}`; })() : "")),
    ...(groups.length ? groups.map((g) => {
      const c = CODES[g.code] || { code: g.code, title: "", meaning: "", action: "", severity: "warn" };
      const total = g.list.reduce((a, [x, y]) => a + ((y ?? t1) - x), 0), last = g.list[g.list.length - 1];
      const occ = h("div", { class: "occ" }, ...[...g.list].reverse().slice(0, 30).map(([x, y]) =>
        h("button", { onclick: () => openChartAt({ kind: c.code.startsWith("E") ? "fault" : "warning", t: x }) },
          h("span", {}, dt(x)), h("span", {}, y ? durS(y - x) : T("триває")))));
      return h("details", { class: "grp-err" },
        h("summary", {}, h("span", { class: "code " + (SEV[c.severity] || SEV.warn)[1] }, g.code), h("div", {}, h("b", {}, c.title),
          h("small", {}, T`${g.list.length} ${pl(g.list.length, T("раз"), T("рази"), T("разів"))} · разом ${durS(total)} · останнє ${dt(last[0])}`))),
        alarmCard(c), h("div", { class: "sub-h" }, T("Випадки (торкніться — графік)")), occ);
    }) : [h("div", { class: "ok-line" }, h("i"), T("За 30 днів аварій і попереджень не було"))]));
  box.replaceChildren(nowCard, hist);
}
function renderRef() {
  const q = $("#codeSearch").value.trim().toLowerCase();
  const all = Object.values(CODES).filter((c) => !q || `${c.code} ${c.title} ${c.meaning} ${c.action}`.toLowerCase().includes(q));
  const part = (label, list) => list.length ? [h("div", { class: "grp" }, label), h("div", {}, ...list.map((c) =>
    h("details", { class: "ref" }, h("summary", {}, h("span", { class: "code " + (SEV[c.severity] || SEV.warn)[1] }, c.code), h("b", {}, c.title)), alarmCard(c))))] : [];
  $("#refList").replaceChildren(...part(T("Аварії (E) — інвертор зупиняється"), all.filter((c) => c.kind === "fault")),
    ...part(T("Попередження (W) — інвертор працює, але є проблема"), all.filter((c) => c.kind === "warning")),
    ...(all.length ? [] : [h("div", { class: "empty" }, Object.keys(CODES).length ? T("Нічого не знайдено") : T("Довідник ще завантажується"))]));
}
$("#codeSearch").addEventListener("input", renderRef);

// ---------- battery ----------
const MOD_OFF = { _soc: 10, _soh: 10, _voltage: 8, _current: 9, _cycle_count: 11, _max_cell_temperature: 12, _min_cell_temperature: 13, _max_cell_voltage: 14, _min_cell_voltage: 15, _cell_no_v_max: 17, _cell_no_v_min: 17, _firmware_version: 18, _full_capacity: 3, _charge_current_limit: 5, _discharge_current_limit: 6, _serial_number: 19 };
let bRange = 259200, lastBat = 0, BATD = {};
function renderBattery() {
  const n = now(), soc = V("soc");
  const pic = $("#bPic"), art = batArt(), pk = JSON.stringify(art); if (pic.dataset.k !== pk) { pic.dataset.k = pk; pic.innerHTML = `<svg viewBox="12 0 76 96" aria-hidden="true">${ART.bat(art)}</svg>`; }
  $("#bRunway").replaceChildren(h("p", { class: "b-soc" }, nb(T`Заряд ${nf(soc)} %`)), ...runwayOf(n));
  const yes = (k) => (V(k) == null ? "—" : V(k) ? T("дозволено") : T("заборонено")), kv = (l, v, sub) => h("div", {}, h("dt", {}, l), h("dd", {}, nb(v), sub ? h("small", {}, nb(sub)) : null));
  $("#bLimits").replaceChildren(
    kv(T("Розряджати до"), `${S("eod_soc") ?? "—"} %`, T("коли мережа є")), kv(T("Розряджати до"), `${S("eps_eod_soc") ?? "—"} %`, T("коли мережі немає")),
    kv(T("Напруга заряду"), T`${nf(V("bms_chg_v_ref"), 1)} В`), kv(T("Відсічка розряду"), T`${nf(V("bms_dischg_cutoff_v"), 1)} В`),
    kv(T("Заряд від BMS"), yes("i90_b7_bms_status_5_bit7_charge_allowed"), T`до ${nf(V("bms_max_chg_a"))} А`), kv(T("Розряд від BMS"), yes("i90_b6_bms_status_5_bit6_discharge_allowed"), T`до ${nf(V("bms_max_dischg_a"))} А`));
  if (!$("#bRange").children.length) setupBRange();
  if (Date.now() - lastBat > 60000) loadBatCharts();
  renderModules();
}
function setupBRange() {
  $("#bRange").replaceChildren(...[[T("24 год"), 86400], [T("3 дні"), 259200], [T("7 днів"), 604800]].map(([l, sec]) =>
    h("button", { class: sec === bRange ? "on" : "", onclick: () => { bRange = sec; setupBRange(); if (BATD.soc) batPlots[0].home(); loadBatCharts(); } }, l)));
}
const BAT_KEYS = ["bat_v", "bat_a", "cell_v_min", "cell_v_max", "cell_t_min", "cell_t_max"];
const fetchBat = async (keys, t0, t1, points) => { const hist = await api(`/api/history?keys=${keys.join(",")}&from=${t0}&to=${t1}&points=${points}`); return { t0, t1, step: hist.step, hist }; };
async function loadBatCharts() {
  lastBat = Date.now();
  const t1 = Date.now() / 1000, pts = Math.min(600, innerWidth | 0);
  try {
    const [soc, day] = await Promise.all([fetchBat(["soc"], t1 - bRange, t1, pts), fetchBat(BAT_KEYS, t1 - 86400, t1, pts)]);
    BATD = { soc, day }; if (VIEW === "battery") for (const p of batPlots) p.fresh();
  } catch { for (const id of ["#bSoc", "#bVA", "#bCells", "#bTemp"]) if (!$(id).querySelector("svg")) $(id).replaceChildren(h("div", { class: "empty" }, T("Не вдалося завантажити історію"))); }
}
const batPlots = [["#bSoc", T("Заряд батареї"), "soc", ["soc"], (mk) => [mk([["soc", T("Заряд"), "var(--bat)"]], "%", { legend: false, band: false, fixed: [0, 100], H: 210 })]],
  ["#bVA", T("Напруга і струм батареї"), "day", ["bat_v", "bat_a"], (mk) => { const H = innerWidth < 760 ? 170 : 130; return [mk([["bat_v", T("Напруга"), "var(--bat)"]], "V", { H, few: true }), mk([["bat_a", T("Струм (мінус — розряд)"), "var(--grid)"]], "A", { H, band: false, zero: true, few: true })]; }],
  ["#bCells", T("Напруга комірок"), "day", ["cell_v_min", "cell_v_max"], (mk) => [mk([["cell_v_max", T("найвища"), "var(--home)"], ["cell_v_min", T("найнижча"), "var(--grid)"]], "V", { H: 260, few: true })]],
  ["#bTemp", T("Температура комірок"), "day", ["cell_t_min", "cell_t_max"], (mk) => [mk([["cell_t_max", T("найвища"), "var(--home)"], ["cell_t_min", T("найнижча"), "var(--grid)"]], "°C", { H: 260, few: true })]]]
  .map(([sel, name, d, keys, make], i) => inlinePlot(sel, { name, hint: i ? false : undefined, base: () => (d === "soc" ? bRange : 86400), rest: () => BATD[d], fetch: (a, b, n) => fetchBat(keys, a, b, n),
    paint: (D, a, b, zoomed) => { const box = $(sel), w = box.clientWidth; if (w) box.replaceChildren(...make((srs, u, o) => chart(srs, cropHist(D.hist, a, b), u, a, b, [], { card: false, w, zoomed, xTicks: o.few && w < 420 ? 3 : null, ...o }))); } }));
// one table: the whole bank as the inverter sees it, then each module, so the same quantity is compared along a row
let modAll = false;       // the rows looked at once a month wait under a button
function renderModules() {
  const mods = [];
  for (let m = 1; m <= 4; m++) {
    const g = (suf) => V(`i${5000 + 30 * (m - 1) + MOD_OFF[suf]}_module_${m}${suf}`);
    if (g("_voltage") == null || (!g("_voltage") && !g("_soc"))) continue;
    mods.push(g);
  }
  // the units stand with the name of the row: four modules and the bank then fit the width of a phone
  const td = (v, cls) => h("td", { class: cls || null }, v), hiMv = (x) => (x > 50 ? "warn" : "");
  const mv = (a, b) => (a != null && b != null ? (b - a) * 1000 : null), cell = (v, no) => h("td", {}, nf(v, 3), no ? h("small", { class: "cell-no" }, UK ? `№${no}` : `#${no}`) : null);
  const row = (l, bank, f, cls) => mxRow(l, [bank?.nodeType ? bank : td(bank ?? ""), ...mods.map((g) => { const v = f(g); return v?.nodeType ? v : td(v ?? "—"); })], cls);
  const bs = mv(V("cell_v_min"), V("cell_v_max"));
  const table = mxTable([T("Банк"), ...mods.map((_, i) => String(i + 1))], [
    row(T("Заряд, %"), nf(V("soc")), (g) => nf(g("_soc")), "big"),
    row(T("Напруга, В"), nf(V("bat_v"), 1), (g) => nf(g("_voltage"), 1)),
    row(T("Струм, А"), nf(V("bat_a"), 1), (g) => nf(g("_current"), 1)),
    row(T("Комірка мін, В"), cell(V("cell_v_min")), (g) => cell(g("_min_cell_voltage"), g("_cell_no_v_min")), "rare"),
    row(T("Комірка макс, В"), cell(V("cell_v_max")), (g) => cell(g("_max_cell_voltage"), g("_cell_no_v_max")), "rare"),
    row(T("Розкид, мВ"), td(nf(bs), hiMv(bs)), (g) => { const x = mv(g("_min_cell_voltage"), g("_max_cell_voltage")); return td(nf(x), hiMv(x)); }),
    row(T("Температура, °C"), `${nf(V("cell_t_min"))}–${nf(V("cell_t_max"))}`, (g) => `${nf(g("_min_cell_temperature"))}–${nf(g("_max_cell_temperature"))}`),
    row(T("Ємність, А·год"), nf(V("bat_capacity_ah")), (g) => nf(g("_full_capacity")), "rare"),
    row(T("Здоров'я, %"), nf(V("soh")), (g) => nf(g("_soh"))),
    row(T("Цикли"), nf(V("bms_cycles")), (g) => nf(g("_cycle_count")), "rare"),
    row(T("Ліміт заряду, А"), nf(V("bms_max_chg_a")), (g) => nf(g("_charge_current_limit")), "rare"),
    row(T("Ліміт розряду, А"), nf(V("bms_max_dischg_a")), (g) => nf(g("_discharge_current_limit")), "rare"),
    row(T("Прошивка"), "", (g) => String(g("_firmware_version") ?? "—"), "rare"),
    row(T("Серійний номер"), "", (g) => h("td", { class: "brk-a" }, String(g("_serial_number") || "—")), "rare")]);
  table.querySelector("thead td").textContent = T("Модуль");
  for (const r of table.querySelectorAll("tr.rare")) r.hidden = !modAll;
  $("#modules").replaceChildren(h("div", { class: "mx-wrap" }, table), ...(mods.length ? [h("button", { type: "button", class: "btn ghost wide-b", "aria-expanded": String(modAll), onclick: () => { modAll = !modAll; renderModules(); $("#modules .wide-b").focus(); } }, modAll ? T("Лише головне") : T("Усі показники модулів"))] : []),
    ...(mods.length ? [] : [h("p", { class: "hint" }, T("Дані модулів ще не прочитані"))]));
}

// ---------- settings + all ----------
let allFilter = "input", setKey = "";
// one group of fields as a card; on a wide screen its rows flow in columns
function fieldGroup(id, title, rows, note) {
  return h("article", { class: "sec fgroup", id },
    h("div", { class: "sec-h" }, h("h2", {}, title), h("span", { class: "muted" }, note ?? `${rows.length}`)), h("div", { class: "frows" }, ...rows));
}
// group chips jump to their card instead of hiding the others
function jumpChips(box, groups) {
  box.replaceChildren(...groups.map(([id, l, n]) => h("button", { class: "chip", onclick: () => {
    const el = document.getElementById(id); if (el) scrollTo({ top: el.getBoundingClientRect().top + scrollY - (innerWidth >= 1100 ? 20 : 68), behavior: "smooth" });
  } }, l, h("small", {}, ` ${n}`))));
}
const fieldVal = (f, v) => (typeof v === "boolean" ? h("span", { class: "yn" + (v ? " y" : "") }, v ? T("так") : T("ні")) : fmtField(f, v));
function fieldRow(f, v) {
  const addr = (f.space === "input" ? "I" : "H") + f.addr + (f.bits ? (f.bits[0] === f.bits[1] ? `.${f.bits[0]}` : `.${f.bits[0]}–${f.bits[1]}`) : "") + (f.count > 1 ? `+${f.count - 1}` : "");
  const go = f.space === "input" && typeof v === "number";
  const el = h("div", { class: "row" + (go ? " go" : "") },
    h("div", { class: "n" }, fName(f)), h("div", { class: "val" }, fieldVal(f, v)),
    h("div", { class: "meta" }, h("span", {}, addr), RISK[f.risk] && f.rw === "RW" ? h("span", { class: "tag " + f.risk }, RISK[f.risk]) : null,
      CONF[f.confidence] ? h("span", { class: "tag" }, CONF[f.confidence]) : null));
  return go ? clickable(el, () => { custom = f.key; range = baseRange = 21600; chartAt = null; show("charts"); }) : el;
}
// one-shot commands (reset, clear, restart), not settings: reading them back says nothing about the inverter, so they are not shown
const CMD_KEYS = new Set(["h11_b1_reset_all_settings_to_default", "h11_b2_reset_adjustments_calibration", "h11_b3_clear_energy_counters",
  "h11_b7_restart_inverter", "h114_clear_function", "h179_b2_afci_pv_arc_alarm_clear"]);
const shown = (f) => !CMD_KEYS.has(f.key);
const matchQ = (f, q) => !q || `${f.name_uk} ${f.name_en} ${f.key} ${f.space === "input" ? "i" : "h"}${f.addr}`.toLowerCase().includes(q);
function renderSettings() {
  renderBreaker();
  const st = STATE.settings || {}, q = $("#setSearch").value.trim().toLowerCase();
  const key = `${STATE.settings_t}|${q}|${Object.keys(FIELDS).length}`;
  if (key === setKey) return;                           // settings change rarely: don't rebuild the page on every live tick
  setKey = key;
  $("#setNote").replaceChildren(T("Тут лише перегляд. Змінити основні можна на сторінці "), h("a", { href: "#control" }, T("Керування")), `.${STATE.settings_t ? T` Прочитано з інвертора о ${hm(STATE.settings_t)}.` : ""}`);
  // the settings that decide how the system behaves, in plain words
  const on = (k) => (st[k] == null ? "—" : st[k] ? T("увімкнено") : T("вимкнено")), num = (k, u) => (st[k] == null ? "—" : `${nf(st[k], typeof st[k] === "number" && st[k] % 1 ? 1 : 0)} ${u}`);
  const tile = (l, v, sub, ok) => h("div", { class: ok === true ? "ok" : null }, h("dt", {}, l), h("dd", {}, nb(v)), h("em", {}, nb(sub)));
  $("#setTop").replaceChildren(
    tile(T("Заряд від мережі"), on("h21_b7_ac_charge_enable"), T`до ${num("ac_chg_stop_soc", "%")} · ${num("ac_chg_power_kw", T("кВт"))}`, st.h21_b7_ac_charge_enable),
    tile(T("Нижня межа розряду"), num("eod_soc", "%"), T`коли мережа є · без мережі ${num("eps_eod_soc", "%")}`),
    tile(T("Заряд / розряд, макс."), `${num("chg_power_kw", "")}/ ${num("dischg_power_kw", T("кВт"))}`, T`струм ${num("chg_current_a", "")}/ ${num("dischg_current_a", T("А"))}`),
    tile(T("Резервний вихід (EPS)"), on("h21_b0_eps_enable"), st.h21_b8_seamless_eps_switching ? T("перемикання без перерви") : "", st.h21_b0_eps_enable),
    tile(T("Віддача в мережу"), on("h21_b15_feed_in_grid_enable"), st.h21_b15_feed_in_grid_enable ? T`до ${num("export_limit", T("Вт"))}` : T("нульовий експорт")),
    tile(T("Пріоритет заряду"), on("h21_b11_charge_priority_enable"), st.h21_b10_forced_discharge_enable ? T("примусовий розряд увімкнено") : T("примусовий розряд вимкнено")));
  const groups = SET_GROUPS.map((g) => [g, Object.values(FIELDS).filter((f) => f.space === "holding" && f.group === g && f.kind !== "block" && shown(f) && matchQ(f, q))]).filter(([, r]) => r.length);
  jumpChips($("#setGroups"), groups.map(([g, r]) => ["sg-" + g, GROUPS[g], r.length]));
  $("#setList").replaceChildren(...(groups.length ? groups.map(([g, r]) => fieldGroup("sg-" + g, GROUPS[g], r.map((f) => fieldRow(f, st[f.key]))))
    : [h("div", { class: "empty" }, T("Нічого не знайдено"))]));
}
$("#setSearch").addEventListener("input", () => renderSettings());
let allKey = "", ALL_ROWS = [];
function renderAll() {
  const q = $("#search").value.trim().toLowerCase(), src = { ...STATE.values, ...STATE.settings };
  // The list is built once per filter; live updates only change the values, so a tap, the keyboard focus and selected text survive.
  const key = `${allFilter}|${q}|${Object.keys(FIELDS).length}`, isNum = (f) => typeof src[f.key] === "number";
  if (key === allKey && ALL_ROWS.every((r) => r.num === isNum(r.f))) {
    for (const r of ALL_ROWS) if (String(src[r.f.key]) !== r.raw) { r.raw = String(src[r.f.key]); r.el.children[1].replaceChildren(fieldVal(r.f, src[r.f.key])); }
    return;
  }
  allKey = key; ALL_ROWS = [];
  const all = Object.values(FIELDS).filter(shown);
  const kinds = [["input", T("Усі"), (f) => f.space === "input"], ["unknown", T("Нез'ясовані"), (f) => f.space === "input" && f.confidence !== "ok"]];
  $("#allFilters").replaceChildren(...kinds.map(([k, l, fn]) => h("button", { class: "chip" + (k === allFilter ? " on" : ""), "aria-pressed": String(k === allFilter), onclick: () => { allFilter = k; renderAll(); } },
    l, h("small", {}, ` ${all.filter(fn).length}`))));
  const fl = all.filter(kinds.find(([k]) => k === allFilter)[2]).filter((f) => matchQ(f, q))
    .sort((a, b) => (a.group > b.group ? 1 : a.group < b.group ? -1 : a.addr - b.addr));
  const by = new Map(); for (const f of fl) (by.get(f.group) || by.set(f.group, []).get(f.group)).push(f);
  const groups = [...by.entries()];
  jumpChips($("#allGroups"), groups.map(([g, r]) => ["ag-" + g, GROUPS[g] || g, r.length]));
  $("#allList").replaceChildren(...(groups.length ? groups.map(([g, r]) => fieldGroup("ag-" + g, GROUPS[g] || g, r.map((f) => {
    const el = fieldRow(f, src[f.key]); ALL_ROWS.push({ f, el, raw: String(src[f.key]), num: isNum(f) }); return el;
  }))) : [h("div", { class: "empty" }, T("Нічого не знайдено"))]));
}
// ---------- control: changing the inverter's settings, and the charge automation ----------
// CTL: what the gateway answered last; DRAFT: values typed but not written yet, key -> value; AD: the same for the automation cards
let CTL = null, CTL_T = 0, DRAFT = {}, AD = { limiter: {}, night: {} }, ctlBusy = false;
const AC_TYPE = { 0: T("лише вікно часу"), 1: T("за часом"), 2: T("за напругою батареї"), 3: T("за зарядом батареї") };
const MODE_L = [["off", T("Вимкнено")], ["advise", T("Лише поради")], ["auto", T("Автоматично")]];
const say = (t, bad) => { const m = $("#cMsg"); m.textContent = t || ""; m.classList.toggle("bad", Boolean(bad)); };
const canWrite = () => CTL && !CTL.blocked && CTL.unlocked_s > 0;
function gotControl(r) { CTL = r; CTL_T = Date.now(); renderControl(); }
async function loadControl() { try { gotControl(await api("/api/control")); } catch { if (!CTL) $("#cState").replaceChildren(h("p", { class: "hint" }, T("Не вдалося завантажити. Оновіть сторінку."))); } }
// every action goes through here: one at a time, its result in words, the page rebuilt from the gateway's answer
async function act(path, body, done) {
  if (ctlBusy) return; ctlBusy = true; say(T("Зачекайте…")); $("#v-control").classList.add("busy");
  try { const r = await post(path, body); done?.(r); say(""); gotControl(r); return true; }
  catch (e) { say(e.message, true); await loadControl(); return false; }
  finally { ctlBusy = false; $("#v-control").classList.remove("busy"); }
}
// live ticks: what is typed must survive them, so the page is asked again only while nothing is being edited
function tickControl() {
  if (!CTL) return;
  liveControl();
  const editing = Object.keys(DRAFT).length || Object.keys(AD.limiter).length || Object.keys(AD.night).length || $("#v-control").contains(document.activeElement) && /INPUT|SELECT/.test(document.activeElement.tagName);
  const until = CTL_T + CTL.unlocked_s * 1000;
  if (CTL.unlocked_s && Date.now() > until) { CTL.unlocked_s = 0; loadControl(); }
  else if (!ctlBusy && !editing && (Date.now() - CTL_T > 10000 || ctlSet !== STATE.settings_t)) loadControl();
}
let ctlSet = null;                                           // the reading of the settings that the page shows
function renderControl() { ctlSet = STATE?.settings_t; renderCState(); renderLimiter(); renderNight(); renderCGroups(); renderCSave(); renderJournal(); liveControl(); }
function renderCState() {
  const box = $("#cState");
  if (CTL.view_only) {
    box.replaceChildren(h("p", { class: "nstate" }, T("З інтернету лише перегляд")),
      h("p", { class: "hint" }, T("Змінювати налаштування інвертора й автоматику можна вдома або з пристрою, на якому ввімкнено Tailscale. Так чужий, хто дізнався б пароль, нічого тут не змінить.")));
    return;
  }
  if (CTL.blocked) {
    box.replaceChildren(h("p", { class: "nstate" }, T("Запис в інвертор вимкнено")),
      h("p", { class: "hint" }, T`Причина: ${CTL.blocked}. Дозвіл дається лише на комп'ютері зі шлюзом, у файлі config.json; як саме, написано в README. Поради автоматики працюють і без нього.`));
    return;
  }
  if (STATE?.demo) {
    box.replaceChildren(h("p", { class: "nstate on" }, T("Зміни дозволено")), h("p", { class: "hint" }, T("Це демо: змінюється лише вигаданий інвертор. Після перезапуску все повернеться.")));
    return;
  }
  if (CTL.unlocked_s) {
    box.replaceChildren(h("div", { class: "cst" }, h("div", {}, h("p", { class: "nstate on" }, T("Зміни дозволено")), h("p", { class: "hint" }, T`до ${hm(CTL_T / 1000 + CTL.unlocked_s)}, потім знову знадобиться пароль`)),
      h("button", { class: "btn ghost", type: "button", onclick: () => { DRAFT = {}; act("/api/control/lock", {}); } }, T("Закрити|lock"))));
    return;
  }
  const pw = h("input", { class: "search", type: "password", autocomplete: "current-password", "aria-label": T("Пароль"), placeholder: T("Пароль") });
  box.replaceChildren(h("p", { class: "nstate" }, T("Щоб щось змінити, введіть пароль")), h("p", { class: "hint" }, T("Той самий, що й для входу. Доступ відкриється на 15 хвилин. Неправильне налаштування може вимкнути дім або зашкодити батареї.")),
    h("form", { class: "cpw", onsubmit: (e) => { e.preventDefault(); act("/api/control/unlock", { password: pw.value }); } }, pw, h("button", { class: "btn", type: "submit" }, T("Відкрити"))));
}
// one line of a card: name, hint, control
const cRow = (label, sub, ctl, cls) => h("label", { class: "crow" + (cls ? " " + cls : "") }, h("span", {}, label, sub ? h("small", {}, sub) : null), ctl);
function numIn(o, value, onval) {
  const i = h("input", { class: "cin", type: "number", inputmode: "decimal", min: o.lo ?? null, max: o.hi ?? null, step: o.step ?? "any", value: value ?? "", placeholder: o.ph ?? null });
  i.addEventListener("input", () => onval(i.value.trim() === "" ? null : Number(i.value)));
  return h("span", { class: "cnum" }, i, h("em", {}, o.unit || ""));
}
function selIn(opts, value, onval) {
  const e = h("select", { class: "cin" }, ...opts.map(([v, l]) => h("option", { value: String(v) }, l))); e.value = String(value);
  e.addEventListener("change", () => onval(opts.find(([v]) => String(v) === e.value)[0]));
  return e;
}
function modeSeg(part) {
  const now = AD[part].mode ?? CTL.automation.settings[part].mode;
  return h("div", { class: "seg cseg", role: "group", "aria-label": T("Режим") }, ...MODE_L.map(([m, l]) => {
    const no = CTL.view_only || m === "auto" && !canWrite() && now !== "auto";
    const b = h("button", { type: "button", class: m === now ? "on" : null, "aria-pressed": String(m === now), title: no && !CTL.view_only ? T("Спершу дозвольте зміни вгорі сторінки") : null, onclick: () => {
      if (m === "off") { AD[part] = {}; act("/api/automation", { [part]: { mode: "off" } }); return; }      // off works at once and never asks
      AD[part].mode = m; if (m === CTL.automation.settings[part].mode) delete AD[part].mode;
      part === "limiter" ? renderLimiter() : renderNight(); liveControl();
    } }, l);
    b.disabled = no; return b;
  }));
}
function autoSave(part) {
  const st = CTL.automation.settings[part], ch = Object.entries(AD[part]).filter(([k, v]) => v !== st[k]);
  if (!ch.length) return null;
  const mode = AD[part].mode ?? st.mode, locked = mode === "auto" && !canWrite();
  const b = h("button", { class: "btn", type: "button", onclick: async () => { const d = Object.fromEntries(ch); if (await act("/api/automation", { [part]: d }, () => { AD[part] = {}; FC_T = 0; })) say(T("Збережено")); } }, T("Зберегти"));
  b.disabled = locked;
  return h("div", { class: "nbtn" }, b, h("button", { class: "btn ghost", type: "button", onclick: () => { AD[part] = {}; part === "limiter" ? renderLimiter() : renderNight(); liveControl(); } }, T("Скасувати")), locked ? h("p", { class: "hint" }, T("Щоб зберегти, введіть пароль угорі сторінки.")) : null);
}
// the buttons under a card appear with the first change; the fields themselves are not rebuilt, so the typing goes on
const foot = (part) => { const f = $(`#cf-${part}`); if (f) f.replaceChildren(...[autoSave(part)].filter(Boolean)); };
const lookOnly = (id) => { if (CTL.view_only) for (const e of $(id).querySelectorAll("input, select")) e.disabled = true; };
const aNum = (part, k, o) => { const st = CTL.automation.settings[part]; return numIn(o, AD[part][k] !== undefined ? AD[part][k] : st[k], (v) => { if (v === st[k]) delete AD[part][k]; else AD[part][k] = v; foot(part); }); };
function renderLimiter() {
  const a = CTL.automation, st = a.settings.limiter, mode = AD.limiter.mode ?? st.mode;
  if (mode !== "off" && st.mode === "off" && AD.limiter.max_kw === undefined && a.power_kw >= 1 && a.power_kw <= 15) AD.limiter.max_kw = a.power_kw;      // starts from what the inverter has now
  $("#cLimiter").replaceChildren(h("div", { class: "sec-h" }, h("h2", {}, T("Заряд за напругою мережі"))),
    h("p", { class: "hint" }, T("Коли напруга просідає, заряд від мережі зменшується крок за кроком; коли відновлюється, потужність повертається.")), modeSeg("limiter"),
    h("p", { class: "clive", id: "cLimLive" }),
    ...(mode === "off" ? [] : [h("div", { class: "crows" },
      cRow(T("Зменшувати нижче"), T("найнижча з трьох фаз, довше 30 секунд"), aNum("limiter", "low_v", { lo: 180, hi: 225, step: 1, unit: T("В") })),
      cRow(T("Повертати від"), T("напруга тримається 10 хвилин"), aNum("limiter", "ok_v", { lo: 185, hi: 240, step: 1, unit: T("В") })),
      cRow(T("Звичайна потужність"), T("більше автоматика не ставить"), aNum("limiter", "max_kw", { lo: 0.5, hi: 15, step: 0.1, unit: T("кВт") })),
      cRow(T("Найменша потужність"), null, aNum("limiter", "min_kw", { lo: 0.5, hi: 15, step: 0.1, unit: T("кВт") })),
      cRow(T("Крок"), null, aNum("limiter", "step_kw", { lo: 0.5, hi: 5, step: 0.1, unit: T("кВт") }))),
      h("p", { class: "hint" }, STATE?.breaker_a ? T`Струм теж враховується: від 90 % автомата (${nf(STATE.breaker_a)} А) заряд зменшується.` : [T("Щоб враховувати ще й струм, "), h("a", { href: "#settings" }, T("вкажіть автомат на вводі")), "."])].flat()),
    h("div", { id: "cf-limiter" }));
  foot("limiter"); lookOnly("#cLimiter");
}
function renderNight() {
  const a = CTL.automation, st = a.settings.night, mode = AD.night.mode ?? st.mode, sun = AD.night.sun ?? st.sun;
  const need = [a.window ? null : T("не задано вікно 1"), a.charge_on ? null : T("заряд від мережі вимкнено"), a.by_time ? null : T("заряд починається не за часом")].filter(Boolean);
  $("#cNight").replaceChildren(h("div", { class: "sec-h" }, h("h2", {}, T("Нічний заряд"))),
    h("p", { class: "hint" }, T("За пів години до вікна заряду рахує по годинах, скільки дасть сонце і скільки візьме дім, і заряджає від мережі лише настільки, щоб сонцю вистачило місця.")), modeSeg("night"),
    h("p", { class: "clive", id: "cNightLive" }),
    ...(mode === "off" ? [] : [need.length ? h("p", { class: "cwarn" }, T`Щоб інвертор заряджав уночі, виправте в «Заряд від мережі» нижче: ${need.join(", ")}.`) : null,
      h("div", { class: "crows" },
        cRow(T("Щонайменше до"), T("запас на випадок відключення"), aNum("night", "min_soc", { lo: 20, hi: 100, step: 1, unit: "%" })),
        cRow(T("Щонайбільше до"), null, aNum("night", "max_soc", { lo: 20, hi: 100, step: 1, unit: "%" })),
        cRow(T("Сонце завтра"), null, selIn([["history", T("як останні 3 дні")], ["forecast", T("прогноз погоди")], ["none", T("не враховувати")]], sun, (v) => { AD.night.sun = v; if (v === st.sun) delete AD.night.sun; renderNight(); liveControl(); })),
        ...(sun === "none" ? [] : [cRow(T("Ємність батареї"), null, aNum("night", "battery_kwh", { lo: 1, hi: 200, step: 0.1, unit: T("кВт·год"), ph: a.battery_kwh ? String(a.battery_kwh) : "" }))]),
        ...(sun === "forecast" ? [cRow(T("Широта"), null, aNum("night", "lat", { lo: -66, hi: 66, step: 0.1, unit: "°" })), cRow(T("Довгота"), null, aNum("night", "lon", { lo: -180, hi: 180, step: 0.1, unit: "°" })),
          cRow(T("Потужність панелей"), T("лише для перших днів, далі шлюз навчиться сам"), aNum("night", "kwp", { lo: 0.1, hi: 100, step: 0.1, unit: T("кВт"), ph: "—" })),
          cRow(T("Нахил панелей"), T("0° лежать, 90° стоять; вважається, що дивляться на південь"), aNum("night", "tilt", { lo: 0, hi: 90, step: 1, unit: "°", ph: "35" }))] : [])),
      sun === "forecast" ? h("p", { class: "hint" }, T("Прогноз хмарності дає open-meteo.com. Туди йде лише місце, округлене приблизно до 10 км. Прогноз видно й на сторінці «Зараз». Скільки з цього сонця візьмуть саме ваші панелі, шлюз вчиться на своїй історії за 30 днів. Без інтернету береться середнє за останні 3 дні.")) : null,
      h("div", { id: "cNightAhead" })].filter(Boolean)),
    h("div", { id: "cf-night" }));
  foot("night"); lookOnly("#cNight"); renderAhead(); loadAhead();
}
// what the next night would be decided on, and how such forecasts came out on past days
let AHEAD = null, AHEAD_K = "", AHEAD_OPEN = false;
async function loadAhead() {
  const a = CTL.automation, k = JSON.stringify([a.settings.night, a.window, Math.floor(Date.now() / 18e5)]);
  if (a.settings.night.mode === "off" || k === AHEAD_K) return;
  AHEAD_K = k; AHEAD = null; renderAhead();
  try { AHEAD = (await api("/api/automation/outlook")).plan ?? false; } catch { AHEAD = false; AHEAD_K = ""; }
  renderAhead();
}
function renderAhead() {
  const box = $("#cNightAhead"); if (!box) return;
  if (CTL.automation.settings.night.mode === "off" || AHEAD === false) return box.replaceChildren();
  if (!AHEAD) return box.replaceChildren(h("p", { class: "hint" }, T("Рахую наступну ніч…")));
  const p = AHEAD, day = (t) => new Date(t * 1000).toLocaleDateString(LOCALE, { day: "numeric", month: "short", timeZone: "UTC" }), last = (p.checked || []).slice(-7).reverse();
  const given = (t) => { const x = p.promised?.[new Date(t * 1000).toISOString().slice(0, 10)]; return x == null ? "—" : nf(x, 1); };
  const cell = (l, v, sub) => h("div", {}, h("span", {}, l), h("b", {}, nb(v)), sub ? h("small", {}, nb(sub)) : null);
  box.replaceChildren(...[h("h3", { class: "ahead-h" }, T`Наступна ніч, ${p.from}–${p.to}`),
    h("div", { class: "ahead" }, cell(T("Заряджати до"), `${p.target} %`),
      p.sun_kwh == null ? null : cell(T("Сонце дасть"), T`${nf(p.sun_kwh, 1)} кВт·год`, p.range ? T`імовірно ${nf(p.range[0], 1)}–${nf(p.range[1], 1)}` : null),
      p.load_kwh == null ? null : cell(T("Дім візьме до ночі"), T`${nf(p.load_kwh, 1)} кВт·год`)),
    p.over_kwh >= 0.1 ? h("p", { class: "hint" }, nb(T`Якби зарядити до ${p.max_soc} %, для ${nf(p.over_kwh, 1)} кВт·год сонця не вистачило б місця.`)) : null,
    p.note ? h("p", { class: "hint" }, T`Увага: ${p.note}.`) : null,
    last.length ? h("details", { class: "ahead-d", open: AHEAD_OPEN ? "" : null, ontoggle: (e) => { AHEAD_OPEN = e.target.open; } }, h("summary", {}, T("Як прогноз справджувався")), h("table", { class: "ahead-t" },
      h("thead", {}, h("tr", {}, h("th", {}, T("День")), h("th", {}, T("Напередодні")), h("th", {}, T("Прогноз")), h("th", {}, T("Дали панелі")))),
      h("tbody", {}, ...last.map((c) => h("tr", {}, h("td", {}, day(c.day)), h("td", {}, given(c.day)), h("td", {}, nf(c.said, 1)), h("td", {}, (c.least ? T("понад ") : "") + nf(c.gave, 1)))))),
      h("p", { class: "hint" }, T("кВт·год. «Напередодні»: що обіцяв шлюз увечері перед цим днем. «Прогноз»: що вийшло б за теперішнім розрахунком. «Понад»: батарея була повна, тож панелі могли дати більше. Дні, для яких цього не видно або бракує даних, не показано."))) : null].filter(Boolean));
}
// the lines that change by themselves
function liveControl() {
  const a = CTL.automation, L = $("#cLimLive"), N = $("#cNightLive"), vs = ["r", "s", "t"].map((p) => V("grid_v_" + p)).filter((x) => x > 50);
  const p = S("ac_chg_power_kw"), st = a.settings.limiter;
  if (L) {
    const back = a.usual.limiter != null && st.mode !== "auto" ? T` Повертаю звичайні ${nf(a.usual.limiter, 1)} кВт.` : "";
    const fell = a.limiter_mode !== st.mode ? T(" Записувати не дозволено, тому лише поради.") : "";
    put(L, nb(T`Зараз ${vs.length ? nf(Math.min(...vs)) + T(" В") : T("напруги немає")}, потужність заряду до ${p == null ? "—" : nf(p, 1) + T(" кВт")}${st.mode === "auto" && p < st.max_kw ? T` зі звичайних ${nf(st.max_kw, 1)}` : ""}.${st.mode === "auto" ? T` Змін за добу: ${a.writes_today}.` : ""}${back}${fell}`));
  }
  if (N) { const w = a.window, pl = a.plan; put(N, nb(T`${w ? T`Вікно ${w[0]}–${w[1]}` : T("Вікна заряду немає")}, зараз межа ${a.stop_soc ?? "—"} %.${a.usual.night != null && a.usual.night !== a.stop_soc ? T` Потім повернеться ${a.usual.night} %.` : ""}${pl && a.settings.night.mode !== "off" ? T` Останній план: до ${pl.target} % (${pl.sun_kwh != null ? T`сонце ${nf(pl.sun_kwh, 1)} кВт·год` : pl.note}).` : ""}`)); }
}
function cInput(i, f, v) {
  if (!canWrite() || !i.allowed || v == null) return h("b", { class: "cro" }, nb(cVal(f, v)));      // nothing to press: plain text, not a dead field
  const cur = DRAFT[i.key] !== undefined ? DRAFT[i.key] : v;
  const set = (x) => { if (x === v || x == null || x === "") delete DRAFT[i.key]; else DRAFT[i.key] = x; e.toggleAttribute("data-chg", DRAFT[i.key] !== undefined); const row = e.closest(".crow"); row?.classList.toggle("chg", Boolean(row.querySelector("[data-chg]"))); renderCSave(); };
  let e;
  if (f.kind === "bool") { e = h("button", { type: "button", class: "tgl csw", role: "switch", "aria-checked": String(Boolean(cur)), "aria-label": i.label }, h("i", { "aria-hidden": "true" })); e.onclick = () => { const x = e.getAttribute("aria-checked") !== "true"; e.setAttribute("aria-checked", String(x)); set(x); }; }
  else if (f.kind === "bitfield") e = selIn(Object.keys(f.enum).map((k) => [Number(k), AC_TYPE[k] ?? f.enum[k]]), cur, set);
  else if (f.kind === "time_hm") { e = h("input", { class: "cin", type: "time", value: cur ?? "" }); e.addEventListener("input", () => set(e.value.slice(0, 5))); }
  else e = numIn({ lo: i.lo, hi: i.hi, step: i.step, unit: unitUk(f.unit) }, cur, set);
  e.toggleAttribute("data-chg", DRAFT[i.key] !== undefined); return e;
}
function renderCGroups() {
  const st = STATE?.settings || {};
  if (!Object.keys(FIELDS).length) { $("#cGroups").replaceChildren(); return; }
  $("#cGroups").replaceChildren(...CTL.groups.map((g) => h("article", { class: "sec", id: "cg-" + g.id },
    h("div", { class: "sec-h" }, h("h2", {}, g.title), h("span", { class: "muted" }, !CTL.blocked && !g.items.some((i) => i.allowed) ? T("не дозволено в config.json") : "")),
    h("div", { class: "crows" }, ...cRows(g, st)))));
}
// The rows of a group. A window of time is one row, its start and its end together; windows that are not set wait under one line.
const WIN_OPEN = new Set();
function cRows(g, st) {
  const items = g.items.filter((i) => FIELDS[i.key]), rows = [], off = [], chg = (i) => DRAFT[i.key] !== undefined;
  for (let n = 0; n < items.length; n++) {
    const i = items[n], f = FIELDS[i.key];
    if (f.kind !== "time_hm" || FIELDS[items[n + 1]?.key]?.kind !== "time_hm") {
      rows.push(cRow(i.label || fName(f), i.lo != null ? nb(`${nf(i.lo, i.lo % 1 ? 1 : 0)}–${nf(i.hi)} ${unitUk(f.unit)}`) : null, cInput(i, f, st[i.key]), chg(i) ? "chg" : "")); continue;
    }
    const j = items[++n], ends = [i, j].map((x) => { const e = cInput(x, FIELDS[x.key], st[x.key]); if (e.tagName === "INPUT") e.setAttribute("aria-label", x.label || fName(FIELDS[x.key])); return e; });
    const unset = st[i.key] != null && st[i.key] === st[j.key] && !chg(i) && !chg(j);
    (unset ? off : rows).push(h("div", { class: "crow win" + (chg(i) || chg(j) ? " chg" : "") }, h("span", {}, (i.label || fName(f)).split(",")[0]), h("span", { class: "wins" }, ends[0], h("em", {}, "–"), ends[1])));
  }
  if (off.length) rows.push(h("details", { class: "disc", open: WIN_OPEN.has(g.id) ? "" : null, ontoggle: (e) => WIN_OPEN[e.target.open ? "add" : "delete"](g.id) }, h("summary", {}, h("span", {}, T`Незадані вікна часу: ${off.length}`)), ...off));
  return rows;
}
const cItem = (k) => { for (const g of CTL.groups) for (const i of g.items) if (i.key === k) return [i, g]; return []; };
const cVal = (f, v) => (f.key === "h120_b1_ac_charge_type" ? AC_TYPE[v] ?? "—" : fmtField(f, v));
function renderCSave() {
  const box = $("#cSave"), keys = Object.keys(DRAFT); box.hidden = !keys.length; if (box.hidden) { box.replaceChildren(); return; }
  box.replaceChildren(h("button", { class: "btn ghost", type: "button", onclick: () => { DRAFT = {}; renderControl(); } }, T("Скасувати")), h("button", { class: "btn", type: "button", onclick: askWrite }, T`Записати (${keys.length})`));
}
// the last look before the inverter is changed: old and new side by side
function askWrite() {
  const st = STATE.settings, list = Object.entries(DRAFT).map(([k, v]) => ({ key: k, value: v, was: st[k] })), d = $("#ask");
  const busy = CTL.automation.settings.limiter.mode === "auto" && "ac_chg_power_kw" in DRAFT;
  const ok = h("button", { class: "btn", type: "button", onclick: async () => { d.close(); if (await act("/api/control/set", { changes: list }, () => { DRAFT = {}; })) say(T("Записано й перевірено зчитуванням")); } }, T("Записати в інвертор"));
  d.replaceChildren(h("div", { class: "sec-h" }, h("h2", { id: "askT" }, T("Записати в інвертор?"))),
    h("dl", { class: "kv" }, ...list.map((c) => { const f = FIELDS[c.key], [i, g] = cItem(c.key); return h("div", {}, h("dt", {}, i.label || fName(f), h("small", {}, g.title)), h("dd", {}, nb(`${cVal(f, c.was)} → ${cVal(f, c.value)}`))); })),
    ...(busy ? [h("p", { class: "cwarn" }, T("Цією потужністю зараз керує автоматика. Після ручної зміни вона перейде на поради."))] : []),
    h("div", { class: "nbtn" }, ok, h("button", { class: "btn ghost", type: "button", onclick: () => d.close() }, T("Ні"))));
  d.showModal();
}
const WHO = [T("Записано з застосунку"), T("Повернуто попереднє"), T("Автоматика змінила"), T("Автоматика повернула")], CHECKED = T(" (перевірено зчитуванням)");
const cText = (t) => { t = commas(t); for (const w of WHO) if (t.startsWith(w + ": ")) t = t.slice(w.length + 2); return t.endsWith(CHECKED) ? t.slice(0, -CHECKED.length) : t; };
function renderJournal() {
  const rows = CTL.journal, box = $("#cJournal");
  if (!rows.length) { box.replaceChildren(h("p", { class: "hint" }, T("Звідси ще нічого не змінювали."))); return; }
  box.replaceChildren(...rows.slice(0, 12).map((g) => {
    const b = g.undo && !CTL.view_only ? h("button", { class: "btn ghost", type: "button", onclick: () => { if (!canWrite()) { say(T("Щоб повернути попередні значення, введіть пароль угорі сторінки."), true); scrollTo({ top: 0, behavior: "smooth" }); return; } if (confirm(T("Повернути попередні значення?\n\n") + g.texts.map(cText).join("\n"))) act("/api/control/undo", { batch: g.batch }).then((ok) => ok && say(T("Попередні значення повернуто"))); } }, T("Повернути")) : null;
    const partial = g.partial ? h("p", { class: "bad" }, T("Повернення не завершено. Перевірте") + " " + g.remaining.map(a => "H" + a).join(", ")) : null;
    return h("div", { class: "cj" }, h("time", {}, dt(g.t).slice(0, -3)), h("div", { class: g.ok ? null : "bad" }, ...g.texts.map((t) => h("p", {}, cText(t))), partial, g.undone || g.back || g.source === "auto" ? h("small", {}, g.undone ? T("потім повернуто") : g.back ? T("повернення попередніх значень") : T("автоматика")) : null), b);
  }));
}
// ---------- device: the inverter and the link to it ----------
let lastLink = 0;
function renderDevice() {
  const st = STATE.status || {}, kv = (l, v, sub) => h("div", {}, h("dt", {}, l), h("dd", {}, nb(v ?? "—"), sub ? h("small", {}, nb(sub)) : null)), un = (k, u, d = 0) => (V(k) == null ? "—" : `${nf(V(k), d)} ${u}`);
  $("#devInv").replaceChildren(kv(T("Режим"), modeTxt() || "—"), kv(T("Радіатор 1"), un("t_radiator1", "°C")), kv(T("Радіатор 2"), un("t_radiator2", "°C")),
    kv(T("Внутрішній датчик"), un("t_internal", "°C"), T("на цій прошивці завжди показує одне число")), kv(T("Напруга шини"), un("bus1_v", T("В"))), kv(T("Частота EPS"), un("eps_hz", T("Гц"), 2)),
    kv(T("Час роботи"), V("run_time") ? dur(V("run_time") / 3600) : "—"), kv(T("Серійний номер"), V("serial") || S("h2_serial_number") || "—"));
  const link = { online: T("є"), connecting: T("підключення…"), offline: T("немає|link") }[st.link] ?? st.link ?? "—", c = conn();
  $("#devLink").replaceChildren(kv(T("Ця сторінка — шлюз"), c === "nopc" ? T("немає|link") : T("є")), kv(T("Шлюз — донгл інвертора"), link, st.since ? T`з ${dt(st.since)}` : null),
    kv(T("Останні дані"), STATE.t ? T`${agoTxt(age())} тому` : "—"), kv(T("Налаштування прочитано"), STATE.settings_t ? T`о ${hm(STATE.settings_t)}` : "—"), kv(T("Помилок поспіль"), nf(st.errors ?? 0)));
  if (Date.now() - lastLink > 60000) loadLink();
}
$("#devLang").replaceChildren(...LANGS.map(([k, name]) => h("button", { type: "button", lang: k, class: k === LANG ? "on" : null, "aria-pressed": String(k === LANG),
  onclick: () => { if (k !== LANG) setLang(k).catch(() => {}); } }, name)));
const LINK_UK = { setup: T("ще не налаштовано"), online: T("зв'язок є"), connecting: T("підключення"), error: T("помилка"), offline: T("зв'язок втрачено") };
async function loadLink() {
  lastLink = Date.now();
  try {
    const rows = await api(`/api/link?from=${Date.now() / 1000 - 7 * 86400}`);
    $("#linkLog").replaceChildren(...(rows.length ? rows.slice(0, 100).map((r) => h("div", {}, `${dt(r.t)} · ${LINK_UK[r.event] ?? r.event}${r.detail ? " · " + r.detail.replace(/:\s*$/, "") : ""}`)) : [T("Записів немає")]));
  } catch { $("#linkLog").textContent = T("Не вдалося завантажити журнал"); }
}
// ---------- access: who is logged in, and logging out ----------
async function leave(b, everywhere, ask, say) {
  if (!confirm(ask ?? (myPhone() ? T("Вийти на цьому пристрої? Сповіщення на ньому теж вимкнуться.") : T("Вийти на цьому пристрої?")))) return;
  b.disabled = true; say("");
  try {
    if (!everywhere && myPhone()) await Promise.race([disablePush(), new Promise((ok) => setTimeout(ok, 4000))]).catch(() => {});
    await post("/api/auth/logout", { everywhere });
    try { localStorage.removeItem("lux-week-1"); } catch {}
    toLogin();
  } catch { b.disabled = false; say(T("Не вийшло. Перевірте зв'язок і спробуйте ще раз.")); }
}
$("#exit").addEventListener("click", () => leave($("#exit"), false, null, (t) => { if (t) alert(t); }));
// the owner looks at an inverter without a checked map through the map of a similar one: say so on every page
function mapNote() {
  if (STATE.recognised !== false || $("#mapNote")) return;
  const say = h("span", { role: "status" });
  $("#content").prepend(h("article", { class: "sec", id: "mapNote" }, h("p", {}, T("Цифри показано за картою TriP2. Для вашого інвертора її не перевірено, тому змінювати налаштування не можна. "), say),
    h("div", { class: "nbtn" }, h("button", { class: "btn ghost", onclick: () => post("/api/setup/model", { model: "auto" }).then(() => location.reload()).catch((e) => { say.textContent = e.message; }) }, T("Повернути сирі регістри")))));
}
async function loadAccess() {
  const r = await fetch("/api/auth/status", { cache: "no-store" }); if (!r.ok) return;
  const s = await r.json();
  if (!s.inside) return toLogin();
  if (!s.devices) return;                                // a demo: no password and no sessions
  const msg = h("p", { class: "nmsg", role: "status" });
  const out = (label, everywhere, ask) => { const b = h("button", { class: "btn ghost", onclick: () => leave(b, everywhere, ask, (t) => (msg.textContent = t)) }, label); return b; };
  $("#devAccess").replaceChildren(h("p", { class: "hint" }, T`Пристроїв з відкритим входом: ${s.devices}. Пароль скидається лише на ПК зі шлюзом: зупиніть шлюз і видаліть secrets/auth.json.`),
    h("p", { class: "hint" }, h("a", { href: "/setup" }, T("Підключення й домашня мережа"))),
    h("div", { class: "nbtn" }, out(T("Вийти"), false),
      out(T("Вийти на всіх пристроях"), true, T("Вийти на всіх пристроях, також на цьому? Сповіщення й далі приходитимуть; зайвий пристрій прибирається на сторінці «Сповіщення»."))), msg);
  $("#devAccessBox").hidden = false;
}
// ---------- notifications and the current at the main breaker ----------
// amps drawn from the grid on a phase, from power and voltage; the gateway warns with the same numbers (luxlocal\\current.py)
const gridAmps = (p) => { const v = V("grid_v_" + p); return v > 50 && !loadStale() ? Math.max(V("import_w_" + p) || 0, V("export_w_" + p) || 0) / v : null; };
function currentWarn() {
  const lim = STATE?.breaker_a; if (!lim) return null;
  const w = ["r", "s", "t"].map((p) => [p.toUpperCase(), gridAmps(p)]).filter(([, a]) => a >= lim * 0.9).sort((a, b) => b[1] - a[1])[0];
  if (!w) return null;
  const over = w[1] > lim;
  return { code: T("СТРУМ"), severity: over ? "fault" : "warn", title: T`Фаза ${w[0]}: ${over ? T("струм більший за автомат") : T("струм близько до автомата")} ${nf(lim)} А`,
    meaning: over ? T("Автомат може вимкнути фазу.") : T("Запасу майже немає."), action: T("вимкніть щось потужне на цій фазі або зменште потужність заряду від мережі.") };
}
const RULE_UK = [["grid", T("Відключення мережі"), T("зникла чи повернулася мережа або окрема фаза")], ["current", T("Струм на вводі"), T("від 90 % номіналу автомата, довше 45 секунд")],
  ["switching", T("Часті перемикання"), T("мережа ↔ резерв, не частіше ніж раз на пів години")], ["battery", T("Низький заряд"), T("20 % і 10 %")],
  ["alarms", T("Аварії й попередження"), T("коди інвертора та батареї")], ["link", T("Немає зв'язку"), T("шлюз не отримує даних понад 10 хвилин")]];
const BREAKERS = [16, 20, 25, 32, 40, 50, 63];
let NTF = null, nMsg = "";
const myPhone = () => { try { return localStorage.getItem("lux-phone"); } catch { return null; } };
const setMyPhone = (id) => { try { if (id) localStorage.setItem("lux-phone", id); else localStorage.removeItem("lux-phone"); } catch {} };
async function post(path, body) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Lux-Page": "1" }, body: JSON.stringify(body) });
  if (r.status === 401) toLogin();
  const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.error || r.status); return j;
}
const inApp = () => / lux-local-app$/.test(navigator.userAgent);     // the Android app: its WebView has no web push
const canPush = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window && isSecureContext;
async function loadNotify() {
  try { NTF = await api("/api/notify"); } catch { NTF = null; }
  // the browser may have dropped the subscription (site data cleared, permission taken away)
  if (NTF && myPhone() && canPush()) {
    const reg = await navigator.serviceWorker.getRegistration("/").catch(() => null), sub = await reg?.pushManager.getSubscription().catch(() => null);
    if (!sub || Notification.permission !== "granted") { const id = myPhone(); setMyPhone(null); post("/api/notify/unsubscribe", { id }).then((n) => { NTF = n; renderNotify(); }).catch(() => {}); }
  }
  renderNotify();
}
async function busyDo(btn, fn) {
  btn.disabled = true; nMsg = "";
  try { await fn(); } catch (e) { nMsg = e.message; }
  btn.disabled = false; renderNotify();
}
// every step names itself and has a time limit, so a failure on a phone can be told from the message alone
async function step(label, sec, fn) {
  for (const m of document.querySelectorAll("#nPhone .nmsg, #nAsk .nmsg")) m.textContent = label + "…";
  let timer; const late = new Promise((_, no) => { timer = setTimeout(() => no(new Error(T`немає відповіді ${sec} с`)), sec * 1000); });
  try { return await Promise.race([fn(), late]); }
  catch (e) { throw new Error(T`Не вийшло. Крок: ${label.toLowerCase()}. Причина: ${e.name && e.name !== "Error" ? e.name + ": " : ""}${e.message || e}`); }
  finally { clearTimeout(timer); }
}
async function enablePush() {
  if (Notification.permission !== "granted") {
    const perm = await step(T("Запит дозволу"), 60, () => Notification.requestPermission());
    if (perm !== "granted") throw new Error(perm === "denied" ? "" : T("Дозвіл не надано: браузер не показав запит або його закрито. Перевірте, чи дозволені сповіщення для самого браузера в налаштуваннях телефона (Застосунки → Chrome → Сповіщення)."));
  }
  await step(T("Встановлення фонового скрипта"), 20, async () => { await navigator.serviceWorker.register("/sw.js", { scope: "/" }); });
  const reg = await step(T("Запуск фонового скрипта"), 20, () => navigator.serviceWorker.ready);
  const bin = atob(NTF.public_key.replace(/-/g, "+").replace(/_/g, "/")), key = Uint8Array.from(bin, (c) => c.charCodeAt(0));
  const opt = { userVisibleOnly: true, applicationServerKey: key };
  const sub = await step(T("Підписка у службі Google"), 45, async () => {
    try { return await reg.pushManager.subscribe(opt); }
    catch (e) { const old = await reg.pushManager.getSubscription(); if (!old) throw e; await old.unsubscribe(); return reg.pushManager.subscribe(opt); }
  });
  const name = /Android/.test(navigator.userAgent) ? T("Телефон Android") : /iPhone|iPad/.test(navigator.userAgent) ? "iPhone" : T("Комп'ютер");
  NTF = await step(T("Реєстрація у шлюзі"), 20, () => post("/api/notify/subscribe", { subscription: sub.toJSON(), name })); setMyPhone(NTF.id);
  await testPush();
}
async function testPush() {
  const r = await post("/api/notify/test", { id: myPhone() }); NTF = r;
  if (!r.ok) throw new Error(T`Служба сповіщень не прийняла повідомлення (${r.error}). Перевірте інтернет на ПК.`);
  nMsg = T("Пробне сповіщення надіслано. Якщо воно не з'явилося за хвилину, перевірте сповіщення браузера в налаштуваннях телефона.");
}
async function disablePush() {
  const reg = await navigator.serviceWorker.getRegistration("/"), sub = await reg?.pushManager.getSubscription(); await sub?.unsubscribe();
  NTF = await post("/api/notify/unsubscribe", { id: myPhone() }); setMyPhone(null);
}
function toggle(label, sub, on, fn) {
  const b = h("button", { class: "tgl", role: "switch", "aria-checked": String(on), onclick: () => busyDo(b, async () => { NTF = await post("/api/notify/settings", fn(!on)); }) },
    h("span", {}, h("b", {}, label), h("small", {}, sub)), h("i", { "aria-hidden": "true" }));
  return b;
}
function renderNotify() {
  if (!NTF) { $("#nPhone").replaceChildren(h("p", { class: "hint" }, T("Не вдалося завантажити. Оновіть сторінку."))); return; }
  const me = NTF.phones.find((p) => p.id === myPhone()), others = NTF.phones.filter((p) => p !== me);
  const btn = (l, fn, cls) => { const b = h("button", { class: "btn" + (cls || ""), onclick: () => busyDo(b, fn) }, l); return b; };
  if (!NTF.enabled) $("#nPhone").replaceChildren(h("p", { class: "nstate" }, T("Сповіщення вимкнено")), h("p", { class: "hint" }, T("У демо-режимі шлюз нічого не надсилає на телефон.")));
  else $("#nPhone").replaceChildren(
    h("p", { class: "nstate" + (me ? " on" : "") }, me ? T("Сповіщення увімкнено") : T("Сповіщення вимкнено")),
    ...(!canPush() ? [h("p", { class: "hint" }, inApp() ? T("Застосунок поки не приймає сповіщень. Увімкніть їх, відкривши цю панель у Chrome на телефоні.")
      : T("Цей браузер не підтримує сповіщень. Відкрийте сторінку в Chrome на телефоні за адресою https."))]
      : me ? [h("div", { class: "nbtn" }, btn(T("Надіслати пробне"), testPush), btn(T("Вимкнути"), disablePush, " ghost"))]
      : Notification.permission === "denied" ? [h("p", {}, T("Браузер заборонив сповіщення для цієї сторінки, тому запит більше не з'являється. Як дозволити:")),
        h("ol", { class: "nsteps" }, h("li", {}, T("Торкніться значка ліворуч від адреси сторінки (два повзунки).")), h("li", {}, T("Відкрийте «Дозволи» → «Сповіщення» й увімкніть їх.")), h("li", {}, T("Якщо пункт сірий: налаштування телефона → Застосунки → Chrome → Сповіщення → дозволити.")), h("li", {}, T("Поверніться сюди й натисніть кнопку."))),
        h("div", { class: "nbtn" }, btn(T("Перевірити ще раз"), async () => { if (Notification.permission === "denied") throw new Error(T("Поки що заборонено.")); await enablePush(); }))]
      : [h("p", { class: "hint" }, T("Повідомлення приходитимуть, навіть коли сторінку закрито. Потрібен інтернет на телефоні й на ПК.")), h("div", { class: "nbtn" }, btn(T("Увімкнути сповіщення"), enablePush))]),
    h("p", { class: "nmsg", role: "status" }, nMsg),
    ...(me?.error ? [h("p", { class: "hint" }, T`Останнє повідомлення не доставлено: ${me.error}`)] : []),
    ...others.map((p) => h("div", { class: "nother" }, h("span", {}, T`${p.name} · додано ${new Date(p.added * 1000).toLocaleDateString(LOCALE)}`), btn(T("Прибрати"), async () => { NTF = await post("/api/notify/unsubscribe", { id: p.id }); }, " ghost"))));
  const st = NTF.settings;
  $("#nRules").replaceChildren(...RULE_UK.map(([k, l, d]) => toggle(l, d, st.rules[k], (v) => ({ rules: { [k]: v } }))),
    toggle(T("Тиша вночі"), T("з 23:00 до 7:00 лише термінове: відключення, перевантаження, аварії, 10 % заряду"), st.quiet, (v) => ({ quiet: v })));
}
// on a phone without notifications the start page offers them once; "Не зараз" hides the offer for good
function renderAsk() {
  const box = $("#nAsk"); let no = false; try { no = localStorage.getItem("lux-ask") === "no"; } catch {}
  box.hidden = no || Boolean(STATE?.demo) || Boolean(myPhone()) || !canPush() || !/Android|iPhone|iPad/.test(navigator.userAgent);
  if (box.hidden || box.children.length) return;
  const msg = h("p", { class: "nmsg", role: "status" });
  const yes = h("button", { class: "btn", onclick: async () => {
    if (Notification.permission === "denied") return show("notify");       // the steps to allow them are there
    yes.disabled = true;
    try { NTF = await api("/api/notify"); await enablePush(); msg.textContent = nMsg; yes.remove(); later.textContent = T("Закрити"); later.onclick = () => { box.replaceChildren(); renderAsk(); }; }
    catch (e) { msg.textContent = e.message; yes.disabled = false; if (Notification.permission === "denied") show("notify"); }
  } }, T("Увімкнути сповіщення"));
  const later = h("button", { class: "btn ghost", onclick: () => { try { localStorage.setItem("lux-ask", "no"); } catch {} renderAsk(); } }, T("Не зараз"));
  box.replaceChildren(h("p", {}, T("Повідомляти на цей телефон, коли зникне мережа, впаде заряд чи станеться аварія?")), h("div", { class: "nbtn" }, yes, later), msg);
}

// ---------- navigation ----------
// Four sections, each answers one question; the last two hold several pages. The phone shows the four in the bottom bar and the
// pages of the open section under the title; a wide screen shows everything in the side column.
const NAV = [
  { id: "now", l: T("Зараз"), i: "now" },
  { id: "battery", l: T("Батарея"), i: "navbat" },
  { l: T("Історія"), i: "history", kids: [["charts", T("Графіки"), "charts"], ["energy", T("Енергія"), "energy"], ["outages", T("Відключення"), "outage"],
    ["events", T("Події"), "events"], ["alarms", T("Аварії"), "alarm"]] },
  { l: T("Система"), i: "system", kids: [["device", T("Прилад"), "navinv"],
    ["notify", T("Сповіщення"), "bell"], ["settings", T("Налаштування"), "settings"], ["control", T("Керування"), "charge"], ["all", T("Усі дані"), "data"]] }];
const VIEWS = NAV.flatMap((g) => (g.kids ? g.kids.map(([id, l]) => ({ id, l, g })) : [{ id: g.id, l: g.l, g }]));
const viewOf = (id) => VIEWS.find((v) => v.id === id);
const navIco = (k) => ico(k, { role: "blue" });              // one grey for the pages that are not open, see app.css
const badge = () => h("em", { class: "badge", role: "img", hidden: "" });
for (const g of NAV) {
  g.tab = h("a", { class: "tab" + (g.kids ? " par" : ""), href: "#" + (g.id || g.kids[0][0]), "data-v": g.id || g.kids[0][0] }, navIco(g.i), g.l, g.kids?.some(([k]) => k === "alarms") ? badge() : null);
  $("#tabs").append(h("div", { class: "tg" + (g.kids ? " many" : "") }, g.tab, g.kids ? h("div", { class: "kids" }, ...g.kids.map(([k, l, i]) => h("a", { href: "#" + k, "data-v": k }, navIco(i), l, k === "alarms" ? badge() : null))) : null));
}
// the name is written once, in manifest.json: the header, the browser tab, the login page and notifications take it from there
let NAME = "lux-local";
function putName() { const { l, g } = viewOf(VIEW), [a, ...b] = NAME.split(" "); setText("#topTitle", a); setText("#topSub", b.join(" ")); setText("#title", WIDE_SCR.matches ? l : g.l); document.title = VIEW === "now" ? NAME : `${l} — ${NAME}`; }
const WIDE_SCR = matchMedia("(min-width: 1100px)"); WIDE_SCR.addEventListener("change", putName);
fetch("/static/manifest.json").then((r) => r.json()).then((m) => { NAME = m.name; putName(); }).catch(() => {});
// addresses of a block inside a page: #grid was a page of its own until 22.12.2026, old links and notifications still use it
const BLOCKS = { grid: ["now", "#gridBox"] };
const SCR = {};
let tabTap = false, HERE = "now", JUMP = null;            // HERE: the address shown; its scroll position is kept in SCR
if (innerWidth < 1100) $("#v-outages .disc").open = false;
function toBlock(sel) { JUMP = null; const el = $(sel); el.scrollIntoView({ block: "start" }); el.focus({ preventScroll: true }); }
function goTo(raw) { if (location.hash === "#" + raw) { if (BLOCKS[raw]) toBlock(BLOCKS[raw][1]); } else { tabTap = true; location.hash = raw; } }
// opens an address: a page, or a block inside one; `back` returns to the position it was left at
function open(raw, back) {
  const bl = BLOCKS[raw], v = bl ? bl[0] : raw; if (!viewOf(v)) return;
  if (v !== VIEW || !STATE) show(v, false); else { SCR[HERE] = scrollY; hideTip(); }
  HERE = raw;
  const y = back ? SCR[raw] : null;
  if (bl && y == null) { if (STATE) toBlock(bl[1]); else JUMP = bl[1]; } else { JUMP = null; if (y) requestAnimationFrame(() => scrollTo(0, y)); else scrollTo(0, 0); }
}
history.scrollRestoration = "manual";
function show(v, push = true) {
  if (FULL && v !== "charts") setFull(false);
  SCR[HERE] = scrollY; HERE = v; JUMP = null;
  VIEW = v;
  hideTip();
  const { l, g } = viewOf(v);
  for (const x of NAV) x.tab.classList.toggle("on", x === g);
  if (g.kids) { g.tab.href = "#" + v; g.tab.dataset.v = v; }     // the tab reopens the page used last
  for (const a of document.querySelectorAll(".kids a, .tab:not(.par)")) { const on = a.dataset.v === v; if (a.parentNode.className === "kids") a.classList.toggle("on", on); if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); }
  const sub = $("#sub"); sub.hidden = !g.kids;
  sub.replaceChildren(...(g.kids || []).map(([k, t, i]) => h("a", { href: "#" + k, "data-v": k, class: k === v ? "on" : null, "aria-current": k === v ? "page" : null }, navIco(i), t, k === "alarms" ? badge() : null)));
  if (g.kids) { const on = sub.querySelector(".on"); sub.scrollLeft = on.offsetLeft - sub.clientWidth / 2 + on.offsetWidth / 2; }
  putName(); $("#title").hidden = v === "now";
  for (const sec of document.querySelectorAll("#content > .view")) sec.hidden = sec.id !== "v-" + v;
  if (push && location.hash !== "#" + v) location.hash = v;   // a new history entry; hashchange then finds the page already shown
  scrollTo(0, 0);
  if (v === "charts") { setupCharts(); loadCharts(); }
  if (v === "events") loadEvents();
  if (v === "alarms") { loadAlarms(); renderRef(); }
  if (v === "device") { lastLink = 0; loadAccess().catch(() => {}); }
  if (v === "notify") loadNotify();
  if (v === "control") loadControl();
  if (v === "now") { if (PWD) pwPlot.redraw(); if (!PWD || !pwPlot.zoomed()) loadNowCharts(); renderAsk(); if (NETD[netMode]) netPlot.redraw(); }
  if (v === "outages" && OUT) renderOutages();
  if (v === "energy") { wkKey = balKey = ""; renderEnergy(); if (Date.now() - lastWeek > 600000) loadWeek().catch(() => { if (!WEEK) $("#week").replaceChildren(h("div", { class: "empty" }, T("Не вдалося завантажити історію"))); }); }
  if (v === "battery") { lastBat = 0; if (BATD.day) batPlots.forEach((p) => p.redraw()); }
  render();
}
let lastChart = 0;
function render() {
  if (!STATE) return;
  renderHeader();
  if (VIEW === "now") { renderNow(); if (Date.now() - lastNowCharts > 120000 && !document.hidden && !pwPlot.zoomed()) loadNowCharts(); }
  else if (VIEW === "outages") renderGridPage();
  else if (VIEW === "battery") renderBattery();
  else if (VIEW === "energy") { renderEnergy(); if (Date.now() - lastWeek > 600000 && WEEK) loadWeek().catch(() => {}); }
  else if (VIEW === "device") renderDevice();
  else if (VIEW === "settings") renderSettings();
  else if (VIEW === "control") tickControl();
  else if (VIEW === "all") renderAll();
  else if (VIEW === "charts" && !chartAt && Date.now() - lastChart > 60000 && range <= 86400) loadCharts();
  else if (VIEW === "events" && !evExtended && Date.now() - lastEv > 60000 && scrollY < 120) loadEvents();
  else if (VIEW === "alarms" && Date.now() - lastAl > 60000 && !$("#evErrors details[open]")) loadAlarms();   // never closes what is being read
}
let ES = null;
function connectLive() {
  if (ES) ES.close();
  const es = ES = new EventSource("/api/live");
  es.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.profile === "raw" || m.profile === null) return location.reload();   // another inverter without a map: the server has another page for it
    if (!("settings" in m) && STATE) m.settings = STATE.settings;   // the gateway sends settings only when they change
    STATE = m; RX = Date.now() / 1000; SSE_ERR = false; WOKE = 0;
    render();
    mapNote();
  };
  es.onerror = () => {
    if (ES !== es) return;
    SSE_ERR = true;
    if (STATE) renderHeader();
    else { const f = $("#fresh"); f.className = "pill dead"; f.replaceChildren(h("i"), T("немає зв'язку з ПК, повтор…")); }
    if (es.readyState === EventSource.CLOSED) loadAccess().catch(() => {});   // refused, not just lost: maybe the session is over
    if (es.readyState === EventSource.CLOSED) setTimeout(() => { if (ES === es && !document.hidden) connectLive(); }, 5000);
  };
}
// watchdog: the gateway sends something at least every 20 s; silence means a dead connection (phone slept, Wi-Fi changed)
const tick = () => {
  if (!STATE || document.hidden) return;
  renderHeader();
  if (VIEW === "now") { const [title, sub] = finding(now()); setText("#finding", title); setText("#findingSub", nb(sub)); }
  if (VIEW === "device") renderDevice();
};
setInterval(() => { if (STATE && !document.hidden && Date.now() / 1000 - RX > 45) connectLive(); tick(); }, 5000);
// A hidden page closes the stream: nothing is downloaded while the phone is in a pocket. Back on the page, old numbers must
// not pass for live ones: they are marked as old at once, and covered if no fresh message comes within a few seconds.
const resume = () => {
  const old = Date.now() / 1000 - RX > 20;
  if (old || ES?.readyState === EventSource.CLOSED) { if (old && STATE) { WOKE = Date.now(); SSE_ERR = true; setTimeout(tick, 4100); } connectLive(); }
  tick();
};
document.addEventListener("visibilitychange", () => { if (document.hidden) ES?.close(); else if (ES) resume(); });
addEventListener("pageshow", (e) => { if (e.persisted) { loadAccess().catch(() => {}); SSE_ERR = true; if (STATE) connectLive(); tick(); } });
addEventListener("offline", tick);
addEventListener("online", () => { if (STATE) connectLive(); tick(); });
$("#offPeek").addEventListener("click", () => { document.body.classList.toggle("peek"); tick(); });

const navTap = (e) => {
  const a = e.target.closest("a"); if (!a || e.ctrlKey || e.metaKey || e.shiftKey || e.button) return;
  if (a.dataset.v === "charts" && chartAt) { chartAt = null; range = baseRange; if (VIEW === "charts") { setupCharts(); loadCharts(); } }
  if (a.hash === location.hash) { e.preventDefault(); scrollTo({ top: 0, behavior: "smooth" }); } else tabTap = true;
};
// a tapped notification about the grid, while the page is already open
navigator.serviceWorker?.addEventListener("message", (e) => { if (e.data?.go === "grid") goTo("grid"); });
$("#tabs").addEventListener("click", navTap); $("#sub").addEventListener("click", navTap);
// links inside pages open at the top; a link with data-preset opens the charts on that picture
$("#content").addEventListener("click", (e) => { const a = e.target.closest('a[href^="#"]'); if (!a || a.closest("#sub")) return; if (a.hash === location.hash) { const b = BLOCKS[a.hash.slice(1)]; if (b) { e.preventDefault(); toBlock(b[1]); } return; } tabTap = true;
  if (a.dataset.preset) usePreset(a.dataset.preset); });
function usePreset(p) { preset = p; custom = null; chartAt = null; range = baseRange = 86400; LAST = null; $("#chartBox").replaceChildren(); }
$(".skip").addEventListener("click", (e) => { e.preventDefault(); $("main").focus(); });
$("#search").addEventListener("input", renderAll);
addEventListener("hashchange", () => { const raw = location.hash.slice(1) || "now"; if (raw !== HERE) open(raw, !tabTap); tabTap = false; });
// redraw for a new width only (a phone's address bar hiding on scroll fires "resize" without one)
let rz; addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(() => {
  if (Math.abs(innerWidth - lastWidth) < 8) return;
  lastWidth = innerWidth;
  if (VIEW === "charts") loadCharts(); else if (VIEW === "now") { render(); netPlot.redraw(); pwPlot.redraw(); } else if (VIEW === "battery") batPlots.forEach((p) => p.redraw()); else if (VIEW === "energy") { balKey = ""; renderEnergy(); } else if (VIEW === "events") renderEvSum();
}, 250); });
api("/api/fields").then((f) => { for (const x of f.fields) FIELDS[x.key] = x; }).catch(() => {}).finally(() => {
  const start = location.hash.slice(1);
  open(viewOf(start) || BLOCKS[start] ? start : "now", false);
  connectLive();
});
}

