"use strict";
// The language of the page. The texts in the code are Ukrainian; TR (from /lang.js) holds their translations and is empty for Ukrainian.
// T("текст") or T`Заряд ${x} %`; the key of the second is "Заряд {0} %". "Заряд|soc" is "Заряд" with a note for the translator,
// for a word that needs different translations in different places.
const LANG = document.documentElement.lang, UK = LANG === "uk", LOCALE = TR.locale || "uk-UA";
const T = (x, ...v) => {
  const key = typeof x === "string" ? x : x.reduce((a, part, i) => `${a}{${i - 1}}${part}`);
  const text = TR.text?.[key] ?? key.replace(/\|\w+$/, "");
  return v.length ? text.replace(/\{(\d+)\}/g, (_, i) => v[i]) : text;
};
// the choice is kept in this browser; the page is built anew in the other language
async function setLang(lang) {
  let phone = null; try { phone = localStorage.getItem("lux-phone"); } catch {}       // its notifications change with the page
  const r = await fetch("/api/lang", { method: "POST", headers: { "Content-Type": "application/json", "X-Lux-Page": "1" }, body: JSON.stringify({ lang, phone }) });
  if (!r.ok) throw new Error(r.status);
  location.reload();
}
const LANGS = [["uk", "Українська"], ["en", "English"]];
// for the pages without a menu: a small button under the form
const langButton = (el) => el && el.replaceChildren(...LANGS.filter(([k]) => k !== LANG).map(([k, name]) => {
  const b = document.createElement("button"); b.type = "button"; b.className = "quiet"; b.lang = k; b.textContent = name;
  b.addEventListener("click", () => setLang(k).catch(() => {})); return b;
}));
langButton(document.querySelector("#lang"));
