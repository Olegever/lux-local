"use strict";
// For an inverter without a checked register map: its registers as they are. The dashboard opens instead once there is a map.
const $ = (s) => document.querySelector(s);
fetch("/static/manifest.json").then((r) => r.json()).then(({ name }) => { const [a, ...b] = name.split(" "), x = document.createElement("b"); x.textContent = a; $("#brand").replaceChildren(x, b.join(" ")); }).catch(() => {});
async function api(path, body) {
  const r = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json", "X-Lux-Page": "1" }, body: JSON.stringify(body) } : { cache: "no-store" });
  if (r.status === 401) { location.replace("/login"); throw new Error(""); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || T("Шлюз не виконав запит."));
  return j;
}
const last = { input: {}, holding: {} };
function table(space, letter, words) {
  $("#" + space).replaceChildren(...Object.entries(words).map(([a, w]) => {
    const tr = document.createElement("tr");
    if (a in last[space] && last[space][a] !== w) tr.className = "new";       // changed since the last look
    tr.append(...[letter + a, w, "0x" + w.toString(16).toUpperCase().padStart(4, "0")].map((t) => { const td = document.createElement("td"); td.textContent = t; return td; }));
    return tr;
  }));
  last[space] = words;
}
async function look() {
  try {
    const s = await api("/api/state");
    if (s.profile && s.profile !== "raw") return location.replace("/");
    $("#wait").hidden = s.profile === "raw"; $("#raw").hidden = s.profile !== "raw";
    if (s.profile === "raw") {
      const r = await api("/api/raw"), h = r.holding, fw = [h[7], h[8]].map((w) => String.fromCharCode(w & 255, w >> 8)).join("");
      $("#ident").textContent = T`Інвертор назвав себе так: тип ${h[19]}, прошивка ${/^[ -~]{4}$/.test(fw) ? fw : T("невідома")}.`;
      table("input", "I", r.input); table("holding", "H", h);
    } else if (s.status.link === "error") $("#waitMsg").textContent = T("Донгл не відповідає. Перевірте адресу й номери на сторінці підключення.");
    $("#msg").textContent = "";
  } catch (e) { if (e.message) $("#msg").textContent = $("#waitMsg").textContent = e instanceof TypeError ? T("Немає зв'язку зі шлюзом.") : e.message; }
  setTimeout(look, 5000);
}
$("#trip2").addEventListener("click", async () => {
  if (!confirm(T("Показати цифри за картою TriP2? Для вашого інвертора їх ніхто не перевіряв, частина може бути неправильною."))) return;
  try { await api("/api/setup/model", { model: "trip2" }); location.replace("/"); } catch (e) { $("#msg").textContent = e.message; }
});
$("#exit").addEventListener("click", async () => { try { await api("/api/auth/logout", { everywhere: false }); location.replace("/login"); } catch (e) { $("#msg").textContent = e.message; } });
look();
