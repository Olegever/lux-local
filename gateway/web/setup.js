"use strict";
// Connection to the dongle and access from the home network. The server does all the checks, see luxlocal/wizard.py.
const $ = (s) => document.querySelector(s);
fetch("/static/manifest.json").then((r) => r.json()).then(({ name }) => { document.title = T`Підключення — ${name}`; const [a, ...b] = name.split(" "), x = document.createElement("b"); x.textContent = a; $("#brand").replaceChildren(x, b.join(" ")); }).catch(() => {});

async function call(path, body) {
  let r;
  try {
    r = await fetch("/api/setup" + path, body ? { method: "POST", headers: { "Content-Type": "application/json", "X-Lux-Page": "1" }, body: JSON.stringify(body) } : { cache: "no-store" });
  } catch { throw new Error(T("Немає зв'язку зі шлюзом.")); }
  if (r.status === 401) { location.replace("/login"); throw new Error(""); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || T("Шлюз не виконав запит."));
  return j;
}
async function busy(b, text, work) {
  const was = b.textContent; b.disabled = true; b.textContent = text;
  try { return await work(); } finally { b.disabled = false; b.textContent = was; }
}

function showLan(l) {
  $("#lan").checked = l.on; $("#lan").disabled = l.forced; $("#lanOn").hidden = !l.on;
  $("#urls").replaceChildren(...l.urls.map((u) => { const li = document.createElement("li"); li.textContent = u; return li; }));
  if (l.on && !l.urls.length) $("#urls").textContent = T("Адресу цього комп'ютера не визначено, подивіться її в роутері.");
  $("#pin").textContent = l.fingerprint || "";
  if (l.error && !l.on) $("#lanMsg").textContent = T("Доступ не запустився: порт зайнятий або сертифікат пошкоджено. Подробиці в журналі шлюзу.");
}
async function load() {
  try {
    const s = await call("");
    $("#host").value = s.dongle_host; $("#dongle").value = s.dongle_serial; $("#inverter").value = s.inverter_serial;
    $("#open").hidden = s.needed; showLan(s.lan);
    if (!s.can_change) { $("#away").hidden = false; for (const e of document.querySelectorAll("#form input, #form button, #lan")) e.disabled = true; }
    else if (s.needed && !s.dongle_host) search(true);
  } catch (e) { $("#msg").textContent = e.message; }
}

// auto: the page opened with no dongle yet. It does not move the cursor and never replaces what was typed meanwhile.
const search = (auto) => busy($("#scan"), T("Шукаю…"), async () => {
  const pick = (a) => { $("#host").value = a; $("#dongle").focus(); };
  $("#scanMsg").textContent = T("Перевіряю домашню мережу, це кілька секунд."); $("#found").hidden = true;
  try {
    const { found, nets } = await call("/scan", {});
    if (found.length === 1) {
      $("#scanMsg").textContent = T`Схоже на донгл: ${found[0]}`;
      if (!auto) pick(found[0]); else if (!$("#host").value) $("#host").value = found[0];
      return;
    }
    $("#scanMsg").textContent = found.length ? T("Знайдено кілька пристроїв, оберіть один:")
      : nets.length ? T("Донгл не знайдено. Подивіться його адресу в роутері та впишіть.") : T("Домашню мережу не видно. Впишіть адресу донгла з роутера.");
    $("#found").replaceChildren(...found.map((a) => { const b = document.createElement("button"); b.type = "button"; b.className = "quiet"; b.textContent = a; b.addEventListener("click", () => pick(a)); return b; }));
    $("#found").hidden = !found.length;
  } catch (e) { $("#scanMsg").textContent = e.message; }
});
$("#scan").addEventListener("click", () => search(false));

async function connect(force) {
  if (!$("#form").reportValidity()) return;
  $("#msg").textContent = ""; $("#ok").hidden = $("#model").hidden = true;
  await busy(force ? $("#force") : $("#go"), force ? T("Зберігаю…") : T("З'єднуюся…"), async () => {
    try {
      const r = await call("/connect", { dongle_host: $("#host").value, dongle_serial: $("#dongle").value, inverter_serial: $("#inverter").value, force });
      $("#force").hidden = r.ok;
      if (!r.ok) { $("#msg").textContent = r.error; return; }
      $("#ok").textContent = r.checked ? T("Є зв'язок з інвертором, налаштування збережено.") : T("Збережено. Шлюз підключиться, щойно донгл відповість.");
      $("#ok").hidden = $("#open").hidden = false; $("#model").hidden = r.model_known !== false;
    } catch (e) { $("#msg").textContent = e.message; }
  });
}
$("#form").addEventListener("submit", (e) => { e.preventDefault(); if (!$("#go").disabled) connect(false); });
$("#force").addEventListener("click", () => connect(true));
$("#lan").addEventListener("change", async () => {
  const b = $("#lan"), on = b.checked; b.disabled = true; $("#lanMsg").textContent = "";
  try { showLan((await call("/lan", { on })).lan); } catch (e) { b.checked = !on; b.disabled = false; $("#lanMsg").textContent = e.message; }
});
load();
