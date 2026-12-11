// HIC District Dashboard: reads the Task 2 API (same origin) and fills the page.
// Data is inserted with textContent only, never innerHTML, so nothing from the
// API can run as code in the page.

const TARGET = 80; // completeness % at or above this meets the target (green)

const $ = (id) => document.getElementById(id);
const els = {
  select: $("indicator"),
  status: $("status"),
  title: $("title"),
  period: $("period"),
  rows: $("rows"),
  national: $("national"),
  nationalNote: $("national-note"),
  themeToggle: $("theme-toggle"),
};

// Rows of the current table, and how they are sorted.
let tableRows = [];
let sort = { key: "district", dir: 1 };

// ---------------------------------------------------------------- helpers

async function getJSON(url, signal) {
  let response;
  try {
    response = await fetch(url, { signal });
  } catch (error) {
    if (error.name === "AbortError") throw error; // cancelled on purpose, not a network failure
    throw new Error("Could not reach the API. Is the server running?");
  }
  const body = await response.json().catch(() => ({}));
  signal?.throwIfAborted(); // the .catch above would hide a cancel during the body read
  if (!response.ok) {
    const detail = typeof body.detail === "string" ? body.detail : response.statusText;
    throw new Error(`${detail} (HTTP ${response.status})`);
  }
  return body;
}

function formatPeriod(period) {
  const date = new Date(Number(period.slice(0, 4)), Number(period.slice(4)) - 1, 1);
  return date.toLocaleDateString("en-GB", { month: "long", year: "numeric" });
}

const formatNumber = (value) => value.toLocaleString("en-GB");

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function setText(id, text) {
  $(id).textContent = text;
}

function setDelta(id, text, good) {
  const chip = $(id);
  chip.textContent = text;
  chip.className = `delta ${good ? "good" : "low"}`;
}

function bar(className, pct, fillClass = "") {
  const track = el("div", className);
  const fill = el("span", fillClass);
  fill.style.width = `${Math.max(0, Math.min(100, pct))}%`;
  track.append(fill);
  return track;
}

function statusPill(pct) {
  const good = pct >= TARGET;
  const pill = el("span", `pill ${good ? "good" : "low"}`);
  pill.append(el("span", "dot"), document.createTextNode(good ? "Meets target" : "Below target"));
  return pill;
}

function showError(error) {
  els.status.textContent = error.message;
  els.status.hidden = false;
  document.body.classList.remove("loading");
}

// ---------------------------------------------------------------- theme

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  const next = theme === "dark" ? "light" : "dark";
  els.themeToggle.setAttribute("aria-label", `Switch to ${next} mode`);
  els.themeToggle.title = `Switch to ${next} mode`;
}

els.themeToggle.addEventListener("click", () => {
  const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  localStorage.setItem("theme", theme);
  applyTheme(theme);
});
applyTheme(document.documentElement.dataset.theme);

// ---------------------------------------------------------------- data

async function loadIndicators() {
  const indicators = await getJSON("/indicators");
  if (indicators.length === 0) {
    throw new Error("No indicators in the database. Run python task1/extract.py first.");
  }
  els.select.replaceChildren(
    ...indicators.map((ind) => {
      const option = el("option", "", `${ind.name} (${ind.programme_area})`);
      option.value = ind.key;
      return option;
    }),
  );
  // Open on the indicator named in the link (?indicator=malaria), if valid.
  const requested = new URLSearchParams(location.search).get("indicator");
  if (indicators.some((ind) => ind.key === requested)) els.select.value = requested;
  els.select.disabled = false;
  await showIndicator(els.select.value);
}

// Requests of the indicator on screen. Switching indicators cancels them, so a
// slow older response can never overwrite the newer one.
let controller = null;

async function showIndicator(key) {
  controller?.abort();
  controller = new AbortController();
  const { signal } = controller;

  document.body.classList.add("loading");
  els.status.hidden = true;
  try {
    // No period: the API returns the most recent month with data for this indicator.
    const data = await getJSON(`/data?indicator=${encodeURIComponent(key)}`, signal);
    // Completeness and the national total for that same month.
    const [completeness, national] = await Promise.all([
      getJSON(`/completeness?period=${data.period}`, signal),
      getJSON(`/data?indicator=${encodeURIComponent(key)}&period=${data.period}&level=national`, signal),
    ]);
    render(data, completeness, national);
    document.body.classList.remove("loading");
  } catch (error) {
    if (error.name === "AbortError") return; // a newer showIndicator call took over
    throw error;
  }
}

// ---------------------------------------------------------------- rendering

function render(data, completeness, national) {
  els.title.textContent = data.indicator_name;
  els.period.textContent = formatPeriod(data.period);

  // Rows come from the completeness list, which always holds every district,
  // so a district that did not report still appears (as "Not reported").
  const values = new Map(data.values.map((v) => [v.org_unit_id, v.value]));
  tableRows = completeness.districts.map((d) => ({
    district: d.district,
    value: values.get(d.district_id) ?? null,
    completeness: d.completeness_pct,
    missing: d.missing,
  }));

  renderKpis(data, completeness, national);
  renderTable();

  const total = national.values[0];
  els.national.textContent = total ? formatNumber(total.value) : "—";
  els.nationalNote.textContent = national.missing_districts.length
    ? `Sum of reporting districts; excludes ${national.missing_districts.join(", ")}`
    : "Sum of all districts";
}

function renderKpis(data, completeness, national) {
  const total = national.values[0];
  setText("kpi-total", total ? formatNumber(total.value) : "—");
  setText(
    "kpi-total-sub",
    total ? `Sum of ${data.districts_reported} reporting districts` : "No district reported",
  );

  const reportedPct = Math.round((100 * data.districts_reported) / data.districts_expected);
  setText("kpi-reported", `${data.districts_reported} / ${data.districts_expected}`);
  setDelta("kpi-reported-chip", `${reportedPct}%`, reportedPct >= TARGET);
  setText(
    "kpi-reported-sub",
    data.missing_districts.length ? `Missing: ${data.missing_districts.join(", ")}` : "All districts reported",
  );

  const avg = completeness.overall_completeness_pct;
  setText("kpi-completeness", `${Math.round(avg)}%`);
  setDelta("kpi-completeness-chip", avg >= TARGET ? "On target" : `Below ${TARGET}%`, avg >= TARGET);
  setText("kpi-completeness-sub", `Average of all ${completeness.districts.length} districts`);

  const below = completeness.districts.filter((d) => d.completeness_pct < TARGET).length;
  setText("kpi-below", `${below} ${below === 1 ? "district" : "districts"}`);
  setText("kpi-below-sub", `of ${completeness.districts.length} · target ${TARGET}%`);
}

function compare(a, b) {
  const x = a[sort.key];
  const y = b[sort.key];
  if (x === null || y === null) return (x === null) - (y === null); // "Not reported" always last
  return (typeof x === "string" ? x.localeCompare(y) : x - y) * sort.dir;
}

function renderTable() {
  const max = Math.max(1, ...tableRows.map((r) => r.value ?? 0));
  const rows = [...tableRows].sort(compare);

  els.rows.replaceChildren(
    ...rows.map((r) => {
      const tr = el("tr");
      tr.append(el("td", "district", r.district));

      const valueTd = el("td", "num");
      if (r.value === null) {
        valueTd.append(el("span", "not-reported", "Not reported"));
      } else {
        const cell = el("div", "value-cell");
        cell.append(bar("value-bar", (100 * r.value) / max), el("span", "value-text", formatNumber(r.value)));
        valueTd.append(cell);
      }

      const good = r.completeness >= TARGET;
      const compTd = el("td");
      const comp = el("div", "completeness");
      comp.append(
        bar("progress", r.completeness, good ? "good" : "low"),
        el("span", "pct", `${Math.round(r.completeness)}%`),
        statusPill(r.completeness),
      );
      compTd.append(comp);

      const missingTd = el("td");
      if (r.missing.length) {
        const tags = el("div", "tags");
        tags.append(...r.missing.map((key) => el("span", "tag", key)));
        missingTd.append(tags);
      } else {
        missingTd.append(el("span", "muted", "—"));
      }

      tr.append(valueTd, compTd, missingTd);
      return tr;
    }),
  );

  document.querySelectorAll("th[aria-sort]").forEach((th) => {
    const key = th.querySelector("button").dataset.sort;
    th.setAttribute("aria-sort", key !== sort.key ? "none" : sort.dir === 1 ? "ascending" : "descending");
  });
}

// ---------------------------------------------------------------- events

document.querySelectorAll("thead button[data-sort]").forEach((button) => {
  button.addEventListener("click", () => {
    const key = button.dataset.sort;
    // Same column flips the order; a new column starts with the most useful order.
    sort = key === sort.key ? { key, dir: -sort.dir } : { key, dir: key === "district" ? 1 : -1 };
    renderTable();
  });
});

els.select.addEventListener("change", () => {
  const url = new URL(location.href);
  url.searchParams.set("indicator", els.select.value);
  history.replaceState(null, "", url);
  showIndicator(els.select.value).catch(showError);
});

loadIndicators().catch(showError);
