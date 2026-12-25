"use strict";
// Login, or the first password when there is none yet (on the PC, through Tailscale, or in the home network with the one-time code).
const $ = (s) => document.querySelector(s);
let setup = false, timer;
const secs = (s) => (s < 90 ? T`${s} с` : T`${Math.ceil(s / 60)} хв`);
// the name of the dashboard is kept in manifest.json only
fetch("/static/manifest.json").then((r) => r.json()).then(({ name }) => { document.title = T`Вхід — ${name}`; const [a, ...b] = name.split(" "), e = $("#brand"), x = document.createElement("b"); x.textContent = a; e.replaceChildren(x, b.join(" ")); }).catch(() => {});
// numbers of the house kept by the page on this device must not outlive the session
try { localStorage.removeItem("lux-week-1"); } catch {}

async function start() {
  let s;
  try { s = await (await fetch("/api/auth/status", { cache: "no-store" })).json(); }
  catch { $("#lead").hidden = false; $("#lead").textContent = T("Немає зв'язку зі шлюзом. Пробую ще раз…"); setTimeout(start, 5000); return; }
  if (s.inside) return location.replace("/" + location.hash);
  setup = s.can_setup;
  $("#lead").hidden = s.configured;
  if (!s.configured && !setup) { $("#title").textContent = T("Доступ ще не налаштовано"); $("#lead").textContent = T("Пароль можна створити лише вдома або через Tailscale."); return; }
  if (setup) {
    $("#title").textContent = T("Створіть пароль");
    $("#lead").textContent = T("Він відкриватиме панель з будь-якого пристрою. Щонайменше 12 символів, найкраще — кілька випадкових слів.");
    $("#again").hidden = false; $("#pw2").required = true; $("#pw").autocomplete = "new-password"; $("#go").textContent = T("Зберегти й увійти");
    if (s.code) { $("#codeBox").hidden = false; $("#code").required = true; }
  }
  $("#form").hidden = false; (s.code && setup ? $("#code") : $("#pw")).focus();
}
function pause(s, text) {
  clearInterval(timer); $("#go").disabled = true;
  const end = Date.now() + s * 1000, show = () => {
    const left = Math.ceil((end - Date.now()) / 1000);
    if (left > 0) $("#msg").textContent = T`${text} Наступна спроба за ${secs(left)}.`;
    else { clearInterval(timer); $("#go").disabled = false; $("#msg").textContent = ""; }
  };
  show(); timer = setInterval(show, 1000);
}
$("#see").addEventListener("change", (e) => { for (const i of [$("#pw"), $("#pw2")]) i.type = e.target.checked ? "text" : "password"; });
$("#form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const pw = $("#pw").value, go = $("#go");
  if (go.disabled) return;
  if (setup && pw !== $("#pw2").value) { $("#msg").textContent = T("Паролі не збігаються."); $("#pw2").focus(); return; }
  go.disabled = true; $("#msg").textContent = "";
  try {
    const r = await fetch(setup ? "/api/auth/setup" : "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json", "X-Lux-Page": "1" },
      body: JSON.stringify({ password: pw, remember: $("#keep").checked, ...(setup && $("#code").value ? { code: $("#code").value } : {}) }) });
    if (r.ok) return location.replace("/" + location.hash);
    const j = await r.json().catch(() => ({}));
    if (r.status === 409) return location.reload();       // the password was created or removed meanwhile
    if (j.wait) pause(j.wait, j.error); else { go.disabled = false; $("#msg").textContent = j.error || T("Не вийшло увійти."); }
    if (!setup) $("#pw").select();
  } catch { go.disabled = false; $("#msg").textContent = T("Немає зв'язку зі шлюзом."); }
});
start();
