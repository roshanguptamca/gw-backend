const locales = {hi:"हिन्दी",en:"English",mr:"मराठी",gu:"ગુજરાતી",nl:"Nederlands",bn:"বাংলা",ta:"தமிழ்",te:"తెలుగు"};
const language = document.querySelector("#locale");
const category = document.querySelector("#category");
const status = document.querySelector("#status");
const episodes = document.querySelector("#episodes");
for (const [value,label] of Object.entries(locales)) language.add(new Option(label,value));
language.value = "en";
let active;
async function load() {
  active?.abort();
  const controller = new AbortController();
  active = controller;
  status.textContent = "Loading…";
  episodes.replaceChildren();
  const query = new URLSearchParams({locale:language.value});
  if (category.value) query.set("category",category.value);
  try {
    const response = await fetch("/v1/episodes?" + query, {signal:controller.signal});
    if (!response.ok) throw new Error("Catalogue unavailable");
    const rows = await response.json();
    if (active !== controller) return;
    for (const row of rows) {
      const article = document.createElement("article");
      const heading = document.createElement("h3");
      heading.textContent = row.title;
      heading.lang = row.locale;
      article.append(heading);
      if (row.locale !== language.value) {
        const note = document.createElement("p");
        note.textContent = "Available in " + (locales[row.locale] || row.locale);
        article.append(note);
      }
      episodes.append(article);
    }
    status.textContent = rows.length ? "" : "New adventures are coming soon.";
  } catch (error) {
    if (active === controller && error.name !== "AbortError") status.textContent = "Unable to load episodes. Please try again.";
  }
}
language.addEventListener("change",load);
category.addEventListener("change",load);
load();
