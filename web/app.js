"use strict";
// Jaecoo web dashboard. All API data is rendered with textContent / DOM building — never innerHTML.
const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));
const KM_TO_MI = 0.621371;
const SVGNS = "http://www.w3.org/2000/svg";
const RING_C = 2 * Math.PI * 52;
let unit = "mi";
let statsDays = 30;
let socChart, dailyChart;
let last = null;           // last /api/status snapshot
let cmdBusy = false;

// ───────── API ─────────
async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: { "X-Requested-With": "jaecoo-web" }, credentials: "same-origin" };
  if (opts.body !== undefined) { init.method = opts.method || "POST"; init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
  else if (opts.method) init.method = opts.method;
  const r = await fetch(path, init);
  if (r.status === 401 && path !== "/api/login") { showLogin(); throw new Error("Not signed in"); }
  let j = null; try { j = await r.json(); } catch { /* empty */ }
  if (!r.ok) throw new Error((j && j.detail) || `HTTP ${r.status}`);
  return j;
}
const post = (p, body = {}) => api(p, { method: "POST", body });

// ───────── DOM helpers ─────────
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
function icon(name, cls) {
  const s = document.createElementNS(SVGNS, "svg");
  s.setAttribute("class", "ic" + (cls ? ` ${cls}` : ""));
  s.setAttribute("aria-hidden", "true");
  const u = document.createElementNS(SVGNS, "use");
  u.setAttribute("href", `#i-${name}`);
  s.appendChild(u);
  return s;
}
function setText(sel, v) { const e = typeof sel === "string" ? $(sel) : sel; if (e) e.textContent = v; }

// ───────── toasts (aria-live region) ─────────
const TOAST_ICON = { info: "info", ok: "check-circle", error: "alert" };
function toast(msg, opts = {}) {
  if (typeof opts === "number") opts = { ms: opts };
  const box = $("#toasts");
  const t = el("div", "toast");
  const msgEl = el("span", "toast-msg");
  const x = el("button", "toast-x"); x.type = "button"; x.setAttribute("aria-label", "Dismiss"); x.appendChild(icon("x"));
  let timer;
  const h = {
    set(text, type = "info", ms = 4500) {
      t.className = `toast ${type}`;
      if (type === "error") t.setAttribute("role", "alert"); else t.removeAttribute("role");
      const lead = type === "pending" ? el("span", "spinner") : icon(TOAST_ICON[type] || "info");
      lead.setAttribute("aria-hidden", "true");
      msgEl.textContent = text;
      t.replaceChildren(lead, msgEl, x);
      clearTimeout(timer);
      if (ms) timer = setTimeout(h.close, ms);
      return h;
    },
    text(text) { msgEl.textContent = text; },
    close() { clearTimeout(timer); t.remove(); },
  };
  x.addEventListener("click", h.close);
  h.set(msg, opts.type || "info", opts.ms === undefined ? 4500 : opts.ms);
  box.appendChild(t);
  while (box.children.length > 3) box.firstElementChild.remove();
  return h;
}

// ───────── confirm dialog ─────────
function confirmBox(text, yes) {
  const d = $("#modal");
  $("#modal-text").textContent = text;
  $("#modal-yes").textContent = yes || "Yes, do it";
  d.returnValue = "";
  return new Promise((res) => {
    d.addEventListener("close", () => res(d.returnValue === "yes"), { once: true });
    d.showModal();
    $("#modal-no").focus();
  });
}
$("#modal-yes").addEventListener("click", () => $("#modal").close("yes"));
$("#modal-no").addEventListener("click", () => $("#modal").close("no"));
$("#modal").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close("no"); });

// ───────── formatting ─────────
const dist = (km, dp = 0) => km == null ? "—" : (unit === "mi" ? km * KM_TO_MI : km).toFixed(dp);
const distN = (km) => km == null ? "—" : Math.round(unit === "mi" ? km * KM_TO_MI : km).toLocaleString();
const num = (v, dp = 0) => v == null ? "—" : Number(v).toFixed(dp);
function ago(ts) {
  if (!ts) return "never";
  const s = Math.round(Date.now() / 1000 - ts);
  if (s < 60) return "just now"; if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`; return `${Math.round(s / 86400)} d ago`;
}
const when = (ts) => new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
function effLabel(kwh100) {
  if (kwh100 == null) return "—";
  return unit === "mi" ? `${(100 * KM_TO_MI / kwh100).toFixed(1)} mi/kWh` : `${kwh100.toFixed(1)} kWh/100km`;
}
const lc = (s) => s.charAt(0).toLowerCase() + s.slice(1);
function listText(names) {
  if (names.length <= 1) return names.join("");
  const rest = names.slice(1).map(lc);
  return `${[names[0], ...rest.slice(0, -1)].join(", ")} and ${rest[rest.length - 1]}`;
}

// ───────── theme ─────────
const THEME_KEY = "jaecoo-theme";
function getTheme() { try { return localStorage.getItem(THEME_KEY) || "auto"; } catch { return "auto"; } }
function applyTheme(t) {
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
  else delete document.documentElement.dataset.theme;
  $$("#theme-seg button").forEach((b) => { const on = b.dataset.themeSet === t; b.classList.toggle("active", on); b.setAttribute("aria-pressed", String(on)); });
  const bg = getComputedStyle(document.body).backgroundColor;
  $$('meta[name="theme-color"]').forEach((m) => {
    if (t === "auto") { m.content = m.media.includes("dark") ? "#0b0f14" : "#f3f5f8"; } else m.content = bg;
  });
}
$$("#theme-seg button").forEach((b) => b.addEventListener("click", () => {
  const t = b.dataset.themeSet;
  try { if (t === "auto") localStorage.removeItem(THEME_KEY); else localStorage.setItem(THEME_KEY, t); } catch { /* storage blocked */ }
  applyTheme(t);
  if (!$("#tab-stats").hidden && lastStats) drawCharts(lastStats.st, lastStats.hist);
}));
applyTheme(getTheme());
window.matchMedia("(prefers-color-scheme: dark)").addEventListener?.("change", () => {
  if (getTheme() === "auto" && !$("#tab-stats").hidden && lastStats) drawCharts(lastStats.st, lastStats.hist);
});

// ───────── login ─────────
function showLogin() {
  clearInterval(timer);
  $("#app").hidden = true; $("#login").hidden = false; $("#login-pw").focus();
}
function showApp() { $("#login").hidden = true; $("#app").hidden = false; }
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault(); $("#login-err").textContent = "";
  const btn = e.submitter || $("#login-form button"); btn.disabled = true;
  try { await post("/api/login", { password: $("#login-pw").value }); $("#login-pw").value = ""; showApp(); boot(); }
  catch (err) { $("#login-err").textContent = err.message; }
  finally { btn.disabled = false; }
});

// ───────── tabs ─────────
const TABS = ["overview", "controls", "stats", "health", "log", "account"];
function showTab(name, fromHash = false) {
  if (!TABS.includes(name)) name = "overview";
  $$(".nav-btn").forEach((b) => {
    const on = b.dataset.tab === name;
    b.classList.toggle("active", on);
    if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
  $$(".tab").forEach((t) => (t.hidden = t.id !== `tab-${name}`));
  if (!fromHash && location.hash !== `#${name}`) history.replaceState(null, "", `#${name}`);
  window.scrollTo(0, 0);
  if ($("#app").hidden) return;
  if (name === "stats") loadStats();
  if (name === "log") loadEvents();
  if (name === "health") loadHealth();
}
$$(".nav-btn").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
window.addEventListener("hashchange", () => showTab(location.hash.slice(1), true));

// ───────── status rendering ─────────
const isCharging = (b) => b.charge_state === "Charging";

function renderHeader(s) {
  setText("#car-name", s.vehicle.name || "Jaecoo");
  const lb = $("#live-badge");
  lb.classList.toggle("live", !!s.live);
  setText(lb.lastElementChild, s.live ? "Awake" : "Parked");
  const ol = $("#online");
  ol.hidden = s.online == null;
  ol.textContent = s.online ? "Online" : "Offline";
  ol.classList.toggle("off", s.online === false);
  ol.classList.toggle("on", s.online === true);
  setText("#updated", (s.status.last_read ? `Read ${ago(s.status.last_read)}` : "Not read yet")
    + (s.status.last_mqtt ? ` · push ${ago(s.status.last_mqtt)}` : ""));

  const sess = s.status.session;
  const banner = $("#banner");
  if (sess !== "ok") {
    banner.classList.remove("busy");
    setText("#banner-text", sess === "none" ? "Not signed in to your car account. Go to Account and email yourself a code."
      : (s.status.session_detail || "Car session problem. Check the Account tab."));
    $("#banner-action").hidden = false;
    banner.hidden = false;
  } else if (s.status.busy) {
    banner.classList.add("busy");
    setText("#banner-text", s.status.busy);
    $("#banner-action").hidden = true;
    banner.hidden = false;
  } else banner.hidden = true;
}
$("#banner-action").addEventListener("click", () => showTab("account"));

function renderBattery(s) {
  const b = s.battery;
  setText("#soc", num(b.soc));
  const pct = Math.max(0, Math.min(100, b.soc || 0));
  $("#ring-val").style.strokeDashoffset = String(RING_C * (1 - pct / 100));
  const ring = $("#ring");
  ring.classList.toggle("low", b.soc != null && b.soc < 15);
  ring.classList.toggle("mid", b.soc != null && b.soc >= 15 && b.soc < 30);
  ring.classList.toggle("charging", isCharging(b));
  ring.classList.toggle("stale", !s.live);
  ring.setAttribute("aria-label", b.soc == null ? "Battery unknown" : `Battery ${num(b.soc)} percent`);

  const age = $("#soc-age");
  age.classList.toggle("live", !!s.live);
  age.replaceChildren(icon(s.live ? "check-circle" : "clock"), document.createTextNode(s.live ? "Live" : `as of ${ago(b.soc_ts)}`));
  const kwh = b.soc != null ? (b.soc / 100 * b.capacity_kwh).toFixed(1) : null;
  setText("#soc-note", kwh ? `≈ ${kwh} of ${b.capacity_kwh} kWh` : "");

  setText("#range-ev", dist(b.range_ev));
  setText("#range-total", b.range_total ? distN(b.range_total) : "—");
  setText("#range-fuel", b.range_fuel != null ? distN(b.range_fuel) : "—");
  setText("#fuel-l", num(b.fuel_pct ?? b.fuel_l));
  setText("#fuel-unit", b.fuel_pct != null ? `% ≈ ${num(b.fuel_l)} L` : "L");
  if (unit === "mi") { setText("#econ", b.avg_fuel_l100 ? (282.481 / b.avg_fuel_l100).toFixed(0) : "—"); setText("#econ-unit", "mpg"); }
  else { setText("#econ", b.avg_fuel_l100 ? num(b.avg_fuel_l100, 1) : "—"); setText("#econ-unit", "L/100km"); }
  setText("#odo", s.odometer != null ? distN(s.odometer) : "—");
  const sp = $("#speed");
  sp.hidden = !s.speed;
  sp.textContent = s.speed ? `Moving · ${dist(s.speed)} ${unit === "mi" ? "mph" : "km/h"}` : "";
}

function renderCharging(s) {
  const b = s.battery;
  const state = b.plugged ? (b.charge_state || "Plugged in") : (b.charge_state && b.charge_state !== "Not charging" ? b.charge_state : "Unplugged");
  setText("#charge-state", state);
  $("#charge-card").classList.toggle("active", !!b.plugged || isCharging(b));
  const facts = [];
  // power, time left and voltage are stale leftovers once the cable is out
  if (b.charge_power && (b.plugged || isCharging(b))) facts.push(["bolt", `${num(b.charge_power, 1)} kW`]);
  if (b.remain_min && isCharging(b)) facts.push(["clock", `${Math.round(b.remain_min)} min left`]);
  if (b.voltage && b.plugged) facts.push(["gauge", `${num(b.voltage)} V`]);
  if (b.fast_gun && b.fast_gun !== "Not connected") facts.push(["plug", `Rapid charger: ${b.fast_gun.toLowerCase()}`]);
  if (b.schedule) facts.push(["calendar", `Schedule: ${b.schedule.toLowerCase()}`]);
  $("#charge-detail").replaceChildren(...facts.map(([ic, t]) => { const c = el("span", "chip"); c.append(icon(ic), document.createTextNode(t)); return c; }));
  setText("#cs-charge", state);
  $("#cs-charge").className = "state head-aside" + (isCharging(b) ? " on" : "");
  setText("#cs-sched", b.schedule ? `· now ${b.schedule.toLowerCase()}` : "");
}

const DOOR_IDS = { "Front left": "d-fl", "Front right": "d-fr", "Rear left": "d-rl", "Rear right": "d-rr", Boot: "d-boot", Bonnet: "d-bonnet" };
const WIN_IDS = { "Front left": "w-fl", "Front right": "w-fr", "Rear left": "w-rl", "Rear right": "w-rr", Sunroof: "w-sun" };
const TYRE_NAMES = { fl: "Front left", fr: "Front right", rl: "Rear left", rr: "Rear right" };

// An open sunshade is normal, so it never counts as "open" for warnings.
function openSummary(obj, what) {
  const known = Object.entries(obj || {}).filter(([k, v]) => k !== "Sunshade" && (v === true || v === false));
  if (!known.length) return { text: "No data yet", open: [] };
  const open = known.filter(([, v]) => v).map(([k]) => k);
  return { text: open.length ? `${listText(open)} open` : `All ${what} closed`, open };
}

function renderBody(s) {
  for (const [name, id] of Object.entries(DOOR_IDS)) $(`#${id}`).classList.toggle("open", s.doors?.[name] === true);
  for (const [name, id] of Object.entries(WIN_IDS)) $(`#${id}`).classList.toggle("open", s.windows?.[name] === true);

  const d = openSummary(s.doors, "doors");
  const w = openSummary(s.windows, "windows");
  const dd = $("#doors"); dd.textContent = d.text; dd.className = d.open.length ? "t-warn" : "";
  const wd = $("#windows"); wd.textContent = w.text; wd.className = w.open.length ? "t-warn" : "";

  const warns = s.warnings || [];
  for (const k of ["fl", "fr", "rl", "rr"]) {
    const t = s.tyres?.[k] || {}, box = $(`#tyre-${k}`);
    const warn = warns.some((x) => x.startsWith(TYRE_NAMES[k]));
    box.classList.toggle("warn", warn);
    $(`#ty-${k}`).classList.toggle("warn", warn);
    const v = t.bar != null ? (unit === "mi" ? `${(t.bar * 14.5038).toFixed(0)} psi` : `${t.bar} bar`) : "—";
    box.replaceChildren(el("span", "tl", TYRE_NAMES[k]), el("span", "tv", v), el("span", "tt", t.temp != null ? `${t.temp}°C` : ""));
  }

  // lock state: hero pill, security card, controls
  const pill = $("#lock-pill");
  pill.className = "pill" + (s.locked === true ? " ok" : s.locked === false ? " warn" : "");
  pill.replaceChildren(icon(s.locked === false ? "unlock" : "lock"), el("span", null, s.locked == null ? "Lock unknown" : s.locked ? "Locked" : "Unlocked"));
  const allClosed = !d.open.length && !w.open.length && (d.text !== "No data yet" || w.text !== "No data yet");
  setText("#closed-summary", allClosed ? "Doors and windows closed" : [d.open.length ? d.text : "", w.open.length ? w.text : ""].filter(Boolean).join(" · "));
  const ls = $("#lock-state");
  ls.textContent = s.locked == null ? "Unknown" : s.locked ? "Locked" : "Unlocked";
  ls.className = s.locked === false ? "t-warn" : s.locked ? "t-ok" : "";
  const cl = $("#cs-lock");
  cl.textContent = s.locked == null ? "Unknown" : s.locked ? "Locked" : "Unlocked";
  cl.className = "state head-aside" + (s.locked === false ? " warn" : s.locked ? " ok" : "");
  const boot = s.doors?.Boot;
  setText("#cs-boot", boot == null ? "" : `Boot is ${boot ? "open" : "closed"}.`);
  $("#qa-lock").classList.toggle("is-on", s.locked === true);
  $("#qa-unlock").classList.toggle("is-on", s.locked === false);

  const sun = s.windows?.Sunroof, shade = s.windows?.Sunshade;
  const parts = [];
  if (w.text !== "No data yet") {
    const side = Object.entries(s.windows).filter(([k, v]) => !["Sunroof", "Sunshade"].includes(k) && v === true).map(([k]) => k);
    parts.push(side.length ? `Open: ${side.join(", ").toLowerCase()}` : "Side windows closed");
  }
  if (sun != null) parts.push(`sunroof ${sun ? "open" : "closed"}`);
  if (shade != null) parts.push(`sunshade ${shade ? "open" : "closed"}`);
  setText("#cs-windows", parts.length ? `${parts.join(" · ")}.` : "");
}

function renderTheft(v) {
  const t = $("#theft-state");
  t.textContent = v == null ? "Unknown" : v ? "On" : "Off";
  t.className = v === false ? "t-warn" : v ? "t-ok" : "";
  const c = $("#cs-theft");
  c.textContent = v == null ? "Unknown" : v ? "On" : "Off";
  c.className = "state head-aside" + (v === false ? " warn" : v ? " ok" : "");
}
$("#theft-check").addEventListener("click", async (e) => {
  const b = e.currentTarget; b.disabled = true; b.classList.add("pending");
  try { const on = (await post("/api/theft-alarm/read")).on; renderTheft(on); if (last) { last.theft_alarm = on; renderAttention(last); } }
  catch (err) { toast(err.message, { type: "error" }); }
  finally { b.disabled = false; b.classList.remove("pending"); }
});

function renderClimate(s) {
  const c = s.climate || {};
  setText("#t-inside", c.inside != null ? num(c.inside, 1).replace(/\.0$/, "") : "—");
  setText("#t-target", c.target != null ? num(c.target, 1).replace(/\.0$/, "") : "—");
  const sent = c.sent;
  setText("#t-sent", sent && sent.temperature != null ? `Last sent ${num(sent.temperature, 1).replace(/\.0$/, "")}° · ${ago(sent.ts)}` : "");
  const items = Object.entries(c).filter(([k, v]) => k !== "target" && k !== "inside" && typeof v === "boolean");
  const on = items.filter(([, v]) => v).map(([k]) => k);
  const box = $("#climate");
  if (!items.length) box.replaceChildren(el("span", "muted sm", "No data yet"));
  else if (!on.length) box.replaceChildren(el("span", "muted sm", "Everything off"));
  else box.replaceChildren(...on.map((k) => { const ch = el("span", "chip on"); ch.append(icon(/vent/i.test(k) ? "wind" : /heat|defrost/i.test(k) ? "flame" : "fan"), document.createTextNode(k)); return ch; }));

  // control rows reflect reported state
  $$(".tg[data-state]").forEach((row) => {
    const v = c[row.dataset.state];
    const st = row.querySelector(".tg-st");
    st.textContent = v == null ? "" : v ? "On" : "Off";
    st.classList.toggle("on", v === true);
    row.classList.toggle("is-on", v === true);
    row.querySelectorAll("button[data-v]").forEach((b) => b.classList.toggle("current", v != null && (b.dataset.v === "on") === v));
  });
  const hv = c.Climate;
  const cs = $("#cs-climate");
  cs.textContent = hv == null ? "Unknown" : hv ? "On" : "Off";
  cs.className = "state head-aside" + (hv ? " on" : "");
  $("#qa-clima").classList.toggle("is-on", hv === true);
}

function renderLocation(s) {
  if (!s.position) return;
  const { lat, lon, ts } = s.position;
  const loc = $("#loc");
  loc.textContent = `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
  loc.classList.remove("muted");
  setText("#loc-age", ago(ts));
  const a = $("#maps-link");
  a.href = `https://www.google.com/maps/search/?api=1&query=${lat},${lon}`;
  a.hidden = false;
}

// Attention card: only what needs action; rebuilt only when it changes.
let attSig = "";
function renderAttention(s) {
  const items = [];
  if (s.locked === false) items.push({ ic: "unlock", t: "Car is unlocked", cmd: "blocca", act: "Lock", label: "Lock" });
  const doorIcon = (k) => (k === "Boot" ? "boot" : "car");
  for (const [k, v] of Object.entries(s.doors || {})) {
    if (v !== true) continue;
    items.push(k === "Boot" ? { ic: "boot", t: "Boot is open", cmd: "baule_chiudi", act: "Close", label: "Close boot" }
      : { ic: doorIcon(k), t: k === "Bonnet" ? "Bonnet is open" : `${k} door is open` });
  }
  const side = Object.entries(s.windows || {}).filter(([k, v]) => v === true && !["Sunroof", "Sunshade"].includes(k)).map(([k]) => k);
  if (side.length) items.push({ ic: "window", t: side.length === 4 ? "All windows are open" : `${listText(side)} window${side.length > 1 ? "s" : ""} open`, cmd: "finestrini_chiudi", act: "Close", label: "Close windows" });
  if (s.windows?.Sunroof === true) items.push({ ic: "sun", t: "Sunroof is open", cmd: "tetto_chiudi", act: "Close", label: "Close sunroof" });
  if (s.theft_alarm === false) items.push({ ic: "shield-off", t: "Theft alarm is off", cmd: "alarm_theft_on", act: "Turn on", label: "Theft alarm on" });
  const warns = s.warnings || [];
  const sig = JSON.stringify([items, warns]);
  if (sig === attSig) return;
  attSig = sig;
  $("#attention").hidden = !items.length && !warns.length;
  $("#attention-list").replaceChildren(...items.map((it) => {
    const li = el("li");
    const ic = el("span", "att-ic"); ic.appendChild(icon(it.ic));
    li.append(ic, el("span", "att-t", it.t));
    if (it.cmd) {
      const b = el("button", "btn small cmd", it.act);
      b.type = "button"; b.dataset.cmd = it.cmd; b.dataset.label = it.label;
      b.disabled = cmdBusy;
      b.addEventListener("click", () => runCmd(b, it.cmd));
      li.appendChild(b);
    }
    return li;
  }));
  $("#attention-list").hidden = !items.length;
  $("#warnings").hidden = !warns.length;
  $("#warn-chips").replaceChildren(...warns.map((t) => { const c = el("span", "chip"); c.append(icon("alert"), document.createTextNode(t)); return c; }));
}

function renderAccount(s) {
  const sess = s.status.session;
  const se = $("#sess");
  se.textContent = { ok: "Active", expired: "Expired", none: "Not signed in", error: "Retrying" }[sess] || "—";
  se.className = sess === "ok" ? "t-ok" : sess ? "t-warn" : "";
  setText("#mqtt", s.status.mqtt_connected ? "Connected" : "Not connected");
  setText("#vin", s.vehicle.vin || "—");
  if (s.status.cmd_status) { setText("#cmd-status-text", s.status.cmd_status); $("#cmd-status").hidden = false; }
}

function renderStatus(s) {
  last = s;
  unit = s.distance_unit === "km" ? "km" : "mi";
  $$(".du").forEach((e) => (e.textContent = unit));
  renderHeader(s);
  renderBattery(s);
  renderCharging(s);
  renderBody(s);
  renderTheft(s.theft_alarm);
  renderClimate(s);
  renderLocation(s);
  renderAttention(s);
  renderAccount(s);
  renderUnavailable(s.unavailable || {});
  if (s.vehicle.climate_min) { $("#temp").min = s.vehicle.climate_min; $("#temp").max = s.vehicle.climate_max || 30; syncDial("temp"); }
  setDurations(s.vehicle.climate_durations);
  // start the dials from the last climate request (shared across devices), once per page load
  const cs = s.climate && s.climate.sent;
  if (cs && !renderStatus.dialsSet) {
    renderStatus.dialsSet = true;
    if (cs.temperature != null) $("#temp").value = cs.temperature;
    if (cs.minutes != null) $("#mins").value = nearestDuration(cs.minutes);
    syncDial("temp"); syncDial("mins");
  }
}

async function refresh() {
  try { renderStatus(await api("/api/status")); } catch (e) { /* login shown on 401 */ }
}

$("#btn-read").addEventListener("click", async (e) => {
  const b = e.currentTarget; b.disabled = true; b.classList.add("pending");
  try { const r = await post("/api/read"); renderStatus(r.snapshot); toast(r.message || "Read done", { type: "ok" }); }
  catch (err) { toast(err.message, { type: "error", ms: 8000 }); }
  finally { b.disabled = false; b.classList.remove("pending"); }
});

// commands Jaecoo's permission list doesn't allow on this car: grey them out with the reason
function renderUnavailable(na) {
  $$("[data-cmd]").forEach((b) => {
    const why = na[b.dataset.cmd];
    b.classList.toggle("na", !!why);
    if (why) { b.disabled = true; b.title = `Not available on this car: ${why}`; }
    else { if (b.title.startsWith("Not available")) b.title = ""; if (!cmdBusy && !b.classList.contains("pending")) b.disabled = false; }
  });
  $$(".tg").forEach((row) => {
    const btns = $$("[data-cmd]").filter((b) => row.contains(b));
    row.classList.toggle("na", btns.length > 0 && btns.every((b) => b.classList.contains("na")));
  });
}

// ───────── commands ─────────
function setCmdBusy(on) {
  cmdBusy = on;
  document.body.classList.toggle("cmd-busy", on);
  $$(".cmd").forEach((b) => { if (!b.classList.contains("pending")) b.disabled = on || b.classList.contains("na"); });
}
function flash(btn, cls) {
  btn.classList.add(cls);
  setTimeout(() => btn.classList.remove(cls), 2600);
}
async function runCmd(btn, key, params) {
  if (cmdBusy) { toast("Another command is still running. The car does one thing at a time.", { type: "info" }); return; }
  if (btn.dataset.confirm && !(await confirmBox(btn.dataset.confirm, btn.dataset.yes))) return;
  const label = btn.dataset.label || btn.getAttribute("aria-label") || btn.textContent.trim();
  setCmdBusy(true);
  btn.classList.add("pending"); btn.setAttribute("aria-busy", "true"); btn.disabled = true;
  const t0 = Date.now();
  const t = toast(`Sending “${label}” to the car…`, { type: "pending", ms: 0 });
  const tick = setInterval(() => t.text(`Sending “${label}” to the car… ${Math.round((Date.now() - t0) / 1000)} s`), 1000);
  let ok = false;
  try {
    const r = await post(`/api/command/${encodeURIComponent(key)}`, params ? { params } : {});
    ok = true;
    t.set(`${label}: ${r.message || "done"}`, "ok", 7000);
  } catch (err) {
    t.set(`${label} failed: ${err.message}`, "error", 10000);
  } finally {
    clearInterval(tick);
    btn.classList.remove("pending"); btn.removeAttribute("aria-busy");
    setCmdBusy(false);
    flash(btn, ok ? "done-ok" : "done-err");
    refresh();
    if (ok) setTimeout(refresh, 25000);   // the server re-reads the car ~20 s after a command
  }
}
$$("[data-cmd]").forEach((b) => b.addEventListener("click", () => runCmd(b, b.dataset.cmd)));

// climate dials
let durations = [];   // minutes this car accepts; empty = not known, so any
const nearestDuration = (v) => durations.length ? durations.reduce((a, d) => (Math.abs(d - v) < Math.abs(a - v) ? d : a)) : v;
function setDurations(list) {
  if (!list?.length || String(list) === String(durations)) return;
  durations = list;
  const inp = $("#mins"), v = Number(inp.value);
  inp.min = list[0]; inp.max = list[list.length - 1]; inp.step = 1;
  inp.value = nearestDuration(v);
  syncDial("mins");
}
function syncDial(id) {
  const v = Number($(`#${id}`).value);
  setText(`#${id}-val`, id === "temp" ? (v % 1 ? v.toFixed(1) : String(v)) : String(v));
  const t = Number($("#temp").value), m = Number($("#mins").value);
  $$(".js-clima-sub").forEach((e) => (e.textContent = `${t % 1 ? t.toFixed(1) : t}° · ${m}m`));
}
for (const id of ["temp", "mins"]) {
  const inp = $(`#${id}`);
  inp.addEventListener("input", () => { if (id === "mins") inp.value = nearestDuration(Number(inp.value)); syncDial(id); });
  const step = (dir) => {
    if (id === "mins" && durations.length) {
      const i = durations.indexOf(Number(inp.value)) + dir;
      inp.value = durations[Math.max(0, Math.min(durations.length - 1, i))];
    } else if (dir > 0) inp.stepUp(); else inp.stepDown();
    syncDial(id);
  };
  $(`#${id}-dn`).addEventListener("click", () => step(-1));
  $(`#${id}-up`).addEventListener("click", () => step(1));
}
syncDial("temp");
$$(".js-clima-on").forEach((b) => b.addEventListener("click", () => runCmd(b, "clima_on", { temperature: Number($("#temp").value), minutes: Number($("#mins").value) })));

// charging schedule
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
DAYS.forEach((d, i) => {
  const l = el("label", "day"); const c = el("input");
  c.type = "checkbox"; c.value = i + 1; c.checked = true; c.setAttribute("aria-label", d);
  const sp = el("span", null, d); sp.setAttribute("aria-hidden", "true");
  l.append(c, sp); $("#sched-days").appendChild(l);
});
$$(".presets [data-days]").forEach((b) => b.addEventListener("click", () => {
  const set = b.dataset.days.split(",");
  $$("#sched-days input").forEach((c) => (c.checked = set.includes(c.value)));
}));
$("#sched-on").addEventListener("click", (e) => {
  const days = $$("#sched-days input:checked").map((c) => Number(c.value));
  if (!days.length) return toast("Pick at least one day", { type: "error" });
  runCmd(e.currentTarget, "ricarica_prog_on", { start: $("#sched-start").value, minutes: Math.round(Number($("#sched-hours").value) * 60), days });
});
$("#refresh-full").addEventListener("click", async (e) => {
  if (!(await confirmBox("This turns the climate on for about a minute so the battery wakes up and reports real values. Go ahead?", "Start refresh"))) return;
  const b = e.currentTarget; b.disabled = true;
  try { toast((await post("/api/refresh-full")).message, { type: "ok" }); refresh(); }
  catch (err) { toast(err.message, { type: "error", ms: 8000 }); }
  finally { b.disabled = false; }
});

// ───────── account ─────────
$("#otp-req").addEventListener("click", async (e) => {
  const b = e.currentTarget; b.disabled = true; b.classList.add("pending");
  const t = toast("Solving captcha and requesting a code…", { type: "pending", ms: 0 });
  try { t.set((await post("/api/otp/request")).message, "ok", 7000); $("#otp-code").focus(); }
  catch (err) { t.set(err.message, "error", 9000); }
  finally { b.disabled = false; b.classList.remove("pending"); }
});
$("#otp-ok").addEventListener("click", async (e) => {
  const b = e.currentTarget; b.disabled = true; b.classList.add("pending");
  try { toast((await post("/api/otp/confirm", { code: $("#otp-code").value.trim() })).message, { type: "ok" }); $("#otp-code").value = ""; refresh(); }
  catch (err) { toast(err.message, { type: "error", ms: 9000 }); }
  finally { b.disabled = false; b.classList.remove("pending"); }
});
$("#otp-code").addEventListener("keydown", (e) => { if (e.key === "Enter") $("#otp-ok").click(); });
$("#sess-check").addEventListener("click", async (e) => {
  const b = e.currentTarget; b.disabled = true; b.classList.add("pending");
  try { const r = await post("/api/session/check"); toast(r.detail || (r.ok ? "Session OK" : "Session not valid"), { type: r.ok ? "ok" : "error" }); refresh(); }
  catch (err) { toast(err.message, { type: "error" }); }
  finally { b.disabled = false; b.classList.remove("pending"); }
});
$("#car-signout").addEventListener("click", async () => {
  if (!(await confirmBox("Sign out of the car account? You'll need a new emailed code to sign back in.", "Sign out"))) return;
  try { await post("/api/session/signout"); toast("Signed out of the car account"); } catch (err) { toast(err.message, { type: "error" }); }
  refresh();
});
$("#web-logout").addEventListener("click", async () => { try { await post("/api/logout"); } catch { /* ignore */ } showLogin(); });

// ───────── stats ─────────
$$("#range-seg button").forEach((b) => b.addEventListener("click", () => {
  $$("#range-seg button").forEach((x) => { x.classList.toggle("active", x === b); x.setAttribute("aria-pressed", String(x === b)); });
  statsDays = Number(b.dataset.days); loadStats();
}));

// Renders a table; with `limit`, shows the first rows and a "Show all" button below.
function table(tb, cols, rows, empty, limit = 0, onRow = null) {
  tb.replaceChildren();
  const wrap = tb.parentElement;
  let more = wrap.nextElementSibling;
  if (!more || !more.classList.contains("more")) { more = el("button", "btn small more"); more.type = "button"; wrap.after(more); }
  more.hidden = !(limit && rows.length > limit);
  if (!more.hidden) {
    more.textContent = `Show all ${rows.length}`;
    more.onclick = () => table(tb, cols, rows, empty, 0, onRow);
  }
  const thead = tb.createTHead().insertRow();
  cols.forEach(([h]) => { const th = el("th", null, h); th.scope = "col"; thead.appendChild(th); });
  const body = tb.createTBody();
  if (!rows.length) { const c = body.insertRow().insertCell(); c.colSpan = cols.length; c.className = "empty"; c.textContent = empty; return; }
  (limit ? rows.slice(0, limit) : rows).forEach((r) => {
    const tr = body.insertRow();
    if (onRow) {
      tr.className = "clickable"; tr.tabIndex = 0;
      tr.addEventListener("click", () => onRow(r));
      tr.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onRow(r); } });
    }
    cols.forEach(([h, f, cls]) => {
      const td = tr.insertCell(); td.textContent = f(r); td.dataset.label = h;
      if (cls) td.className = typeof cls === "function" ? cls(r) : cls;
    });
  });
}

function tile(label, value, sub) {
  const d = el("div", "card tile");
  d.append(el("div", "label", label), el("div", "v", value));
  if (sub) d.appendChild(el("div", "s", sub));
  return d;
}

function chartColors() {
  const cs = getComputedStyle(document.documentElement);
  const g = (n) => cs.getPropertyValue(n).trim();
  return { fg: g("--muted"), line: g("--line"), accent: g("--accent"), fill: g("--chart-fill"), surface: g("--surface"), text: g("--fg") };
}

function chartMsg(canvas, msg) {
  const box = canvas.parentElement;
  let m = box.querySelector(".chart-empty");
  if (!msg) { if (m) m.remove(); return; }
  if (!m) { m = el("div", "chart-empty"); box.appendChild(m); }
  m.textContent = msg;
}

let lastStats = null;
function drawCharts(st, hist) {
  socChart?.destroy(); dailyChart?.destroy(); socChart = dailyChart = null;
  if (typeof Chart === "undefined") {
    chartMsg($("#soc-chart"), "Charts unavailable (Chart.js didn't load)."); chartMsg($("#daily-chart"), "Charts unavailable (Chart.js didn't load).");
    return;
  }
  const c = chartColors();
  const tooltip = { backgroundColor: c.text, titleColor: c.surface, bodyColor: c.surface, padding: 10, cornerRadius: 10, displayColors: false };
  const font = { family: getComputedStyle(document.body).fontFamily, size: 11 };
  const socData = hist.soc.map(([t, v]) => ({ x: t * 1000, y: v }));
  chartMsg($("#soc-chart"), socData.length ? "" : "No battery readings in this range yet.");
  socChart = new Chart($("#soc-chart"), {
    type: "line",
    data: { datasets: [{ label: "Battery %", data: socData, borderColor: c.accent, backgroundColor: c.fill, fill: "origin", pointRadius: 0, pointHoverRadius: 4, borderWidth: 2, tension: 0.25, spanGaps: false }] },
    options: {
      maintainAspectRatio: false, animation: false, parsing: false, interaction: { mode: "nearest", axis: "x", intersect: false },
      plugins: { legend: { display: false }, tooltip: { ...tooltip, callbacks: { title: (i) => new Date(i[0].parsed.x).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }), label: (i) => `${i.parsed.y}%` } } },
      scales: {
        x: { type: "linear", min: socData[0]?.x, max: socData[socData.length - 1]?.x, ticks: { color: c.fg, font, maxTicksLimit: 5, maxRotation: 0, callback: (v) => new Date(v).toLocaleDateString([], statsDays <= 1 ? { hour: "2-digit", minute: "2-digit" } : { month: "short", day: "numeric" }) }, grid: { display: false }, border: { display: false } },
        y: { min: 0, max: 100, ticks: { color: c.fg, font, stepSize: 25, callback: (v) => `${v}%` }, grid: { color: c.line }, border: { display: false } },
      },
    },
  });
  chartMsg($("#daily-chart"), st.daily.length ? "" : "No driving logged in this range yet.");
  dailyChart = new Chart($("#daily-chart"), {
    type: "bar",
    data: { labels: st.daily.map((d) => new Date(`${d.date}T12:00:00`).toLocaleDateString([], { month: "short", day: "numeric" })), datasets: [{ label: unit, data: st.daily.map((d) => Number(dist(d.km, 1))), backgroundColor: c.accent, borderRadius: 4, maxBarThickness: 28 }] },
    options: {
      maintainAspectRatio: false, animation: false,
      plugins: { legend: { display: false }, tooltip: { ...tooltip, callbacks: { label: (i) => `${i.parsed.y} ${unit}` } } },
      scales: { x: { ticks: { color: c.fg, font, maxRotation: 0, autoSkipPadding: 8 }, grid: { display: false }, border: { display: false } },
        y: { beginAtZero: true, ticks: { color: c.fg, font, maxTicksLimit: 5 }, grid: { color: c.line }, border: { display: false } } },
    },
  });
}

let statsSeq = 0;
async function loadStats() {
  const seq = ++statsSeq;
  $("#csv").href = `/api/export.csv?days=${statsDays}`;
  let st, hist;
  try { [st, hist] = await Promise.all([api(`/api/stats?days=${statsDays}`), api(`/api/history?days=${statsDays}`)]); }
  catch (e) { toast(e.message, { type: "error" }); return; }
  if (seq !== statsSeq) return;   // a newer range was picked meanwhile
  unit = st.distance_unit === "km" ? "km" : "mi";
  lastStats = { st, hist };
  const s = st.summary;
  $("#tiles").replaceChildren(
    tile("Distance", `${dist(s.km_total)} ${unit}`, `${s.trips} trips logged`),
    tile(unit === "mi" ? "Electric miles" : "Electric km", s.km_ev != null ? `${dist(s.km_ev)} ${unit}` : "—",
      s.km_ev != null ? `${dist(s.km_fuel)} ${unit} on petrol` : "needs trip data"),
    tile("Efficiency", effLabel(s.kwh_per_100km), s.trip_kwh ? `${s.trip_kwh} kWh used on trips` : "needs trip data"),
    tile("Charged", `${s.kwh_charged} kWh`, `${s.charges} sessions`),
    tile("Parked drain", s.parked_pct_per_day != null ? `${s.parked_pct_per_day}%/day` : "—",
      s.parked_hours ? `${s.parked_soc_lost}% over ${Math.round(s.parked_hours)} h` : "needs more data"),
    tile("Samples", `${s.valid_samples}`, `${s.samples} reads stored`),
  );
  drawCharts(st, hist);

  table($("#trips"), [
    ["When", (r) => when(r.start)], ["Time", (r) => `${r.minutes} min`], ["Distance", (r) => `${dist(r.km, 1)} ${unit}`],
    ["Electric / petrol", (r) => r.km_ev != null ? `${dist(r.km_ev, 1)} / ${dist(r.km_fuel, 1)} ${unit}` : "—"],
    ["Battery", (r) => `${r.soc_start}→${r.soc_end}%`], ["Energy", (r) => r.kwh ? `${r.kwh} kWh` : "—"],
    ["Efficiency", (r) => effLabel(r.kwh_per_100km)], ["Fuel", (r) => r.fuel_l ? `≈ ${r.fuel_l} L` : "—"],
  ], st.trips, "No trips logged yet. Trips appear once the server has seen the car driving.", 10, (r) => openTrip(r.start));
  table($("#charges"), [
    ["When", (r) => when(r.start)], ["Duration", (r) => `${r.minutes} min`], ["Battery", (r) => `${r.soc_start}→${r.soc_end}%`],
    ["Added", (r) => `${r.kwh_added} kWh`], ["Peak", (r) => r.max_kw ? `${r.max_kw} kW` : "—"],
  ], st.charges, "No charging sessions logged yet.", 10);
  table($("#parked"), [
    ["From", (r) => when(r.start)], ["To", (r) => when(r.end)], ["Parked", (r) => `${r.hours} h`],
    ["Battery", (r) => `${r.soc_start}→${r.soc_end}%`], ["Lost", (r) => `${r.soc_lost}% (${r.kwh_lost} kWh)`],
    ["Rate", (r) => `${r.pct_per_day}%/day`, (r) => (r.pct_per_day > 3 ? "badc" : "")],
  ], st.parked, "Not enough data yet. Drain shows up after the car has been parked between two drives or charges.", 10);
}

// ───────── log ─────────
async function loadEvents() {
  let ev;
  try { ev = await api("/api/events?limit=200"); } catch (e) { toast(e.message, { type: "error" }); return; }
  table($("#events"), [
    ["When", (r) => when(r.ts)], ["Type", (r) => r.kind], ["What", (r) => r.name || ""],
    ["Result", (r) => (r.ok === 1 ? "✓ OK" : r.ok === 0 ? "✗ Failed" : ""), (r) => (r.ok === 1 ? "okc" : r.ok === 0 ? "badc" : "")],
    ["Detail", (r) => r.detail || "", "wrap"],
  ], ev, "Nothing yet.", 30);
}
$("#events-reload").addEventListener("click", loadEvents);

// ───────── raw data ─────────
let rawData = null;
function renderRaw() {
  if (!rawData) return;
  const q = $("#raw-filter").value.trim().toLowerCase();
  const keys = [...new Set([...Object.keys(rawData.current), ...Object.keys(rawData.awake)])].sort((a, b) => a.localeCompare(b));
  const rows = keys.filter((k) => !q || k.toLowerCase().includes(q)).map((k) => ({ k, now: rawData.current[k], awake: rawData.awake[k] }));
  const fmt = (v) => v == null ? "" : typeof v === "object" ? JSON.stringify(v) : String(v);
  setText("#raw-count", q ? `${rows.length} of ${keys.length} fields` : `${keys.length} fields`);
  table($("#raw"), [
    ["Field", (r) => r.k, "mono"], ["Latest", (r) => fmt(r.now), "mono"],
    [rawData.awake_ts ? `Last awake (${when(rawData.awake_ts)})` : "Last awake", (r) => fmt(r.awake), "mono"],
  ], rows, q ? "No field matches." : "Nothing received yet. Sign in and wait for a read.");
}
$("#raw-load").addEventListener("click", async (e) => {
  const b = e.currentTarget; b.disabled = true; b.classList.add("pending");
  try { rawData = await api("/api/raw"); renderRaw(); b.textContent = "Reload raw data"; } catch (err) { toast(err.message, { type: "error" }); }
  finally { b.disabled = false; b.classList.remove("pending"); }
});
$("#raw-filter").addEventListener("input", renderRaw);

// ───────── trip detail ─────────
let tripChart = null;
function kvRow(dl, k, v, cls) {
  const d = el("div"); const dd = el("dd", cls, v);
  d.append(el("dt", null, k), dd); dl.appendChild(d); return d;
}
async function openTrip(start) {
  const dlg = $("#trip-dlg"), body = $("#trip-body");
  body.replaceChildren(el("p", "muted", "Loading…"));
  setText("#trip-title", `Trip · ${when(start)}`);
  if (!dlg.open) dlg.showModal();
  let d;
  try { d = await api(`/api/trip?start=${start}`); } catch (e) { body.replaceChildren(el("p", "badc", e.message)); return; }
  const parts = [];
  const tiles = el("div", "tiles");
  tiles.append(
    tile("Distance", `${dist(d.km, 1)} ${unit}`, `${d.minutes} min`),
    tile("Electric / petrol", d.km_ev != null ? `${dist(d.km_ev, 1)} / ${dist(d.km_fuel, 1)}` : "—", d.km_ev != null ? `${unit}, from the car's own counter` : "not reported"),
    tile("Battery used", d.kwh != null ? `${d.kwh} kWh` : "—", `${d.soc_start}→${d.soc_end}%`),
    tile("Efficiency", effLabel(d.kwh_per_100km), d.fuel_l ? `+ ≈ ${d.fuel_l} L fuel` : "battery only"),
    tile("Regenerated", d.regen_kwh ? `${d.regen_kwh} kWh` : "—", "braking / coasting"),
  );
  parts.push(tiles);

  parts.push(el("h3", null, "Where the energy went (estimate)"));
  const tot = Math.max(0.0001, d.kwh || 0);
  const aux = Math.min(tot, d.aux.kwh || 0);
  const bar = el("div", "bar");
  const a1 = el("i", "b-asleep"); a1.style.width = `${(1 - aux / tot) * 100}%`;
  const a2 = el("i", "b-awake"); a2.style.width = `${(aux / tot) * 100}%`;
  bar.append(a1, a2);
  const lg = el("div", "legend");
  const l1 = el("span", null, `Driving ${d.drive_kwh ?? "—"} kWh`); l1.style.setProperty("--c", "var(--accent)");
  const l2 = el("span", null, `Climate & electronics ${d.aux.kwh ?? "—"} kWh (${d.aux.kw} kW)`); l2.style.setProperty("--c", "var(--warn)");
  lg.append(l1, l2);
  parts.push(bar, lg, el("p", "muted xs", `Climate & electronics: ${d.aux.how}. Totals from ${d.method}.`));

  const ul = el("ul", "insights");
  (d.insights || []).forEach((x) => ul.appendChild(el("li", null, x)));
  if (d.insights?.length) parts.push(el("h3", null, "What stood out"), ul);

  if (d.points?.length > 1 && typeof Chart !== "undefined") {
    const box = el("div", "chart"); const cv = el("canvas"); cv.setAttribute("role", "img");
    cv.setAttribute("aria-label", "Battery %, speed and power during the trip"); box.appendChild(cv);
    parts.push(el("h3", null, "During the trip"), box);
    requestAnimationFrame(() => drawTripChart(cv, d.points));
  }

  parts.push(el("h3", null, "By speed"));
  const tb1 = el("table", "stack"); const w1 = el("div", "table-wrap"); w1.appendChild(tb1); parts.push(w1);
  parts.push(el("h3", null, "Electric vs engine"));
  const tb2 = el("table", "stack"); const w2 = el("div", "table-wrap"); w2.appendChild(tb2); parts.push(w2);
  if (d.peaks?.length) {
    parts.push(el("h3", null, "Highest draw"));
    const tb3 = el("table", "stack"); const w3 = el("div", "table-wrap"); w3.appendChild(tb3); parts.push(w3);
    requestAnimationFrame(() => table(tb3, [
      ["When", (r) => new Date(r.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })],
      ["Power", (r) => `${r.kw} kW`], ["Speed", (r) => r.speed != null ? `${Math.round(r.speed)} km/h` : "—"], ["Battery", (r) => `${r.soc}%`],
    ], d.peaks, ""));
  }
  parts.push(el("p", "muted xs", "Estimates: the car sends one power reading per minute while driving, battery % in whole numbers, and doesn't say which part of the car used the energy."));
  body.replaceChildren(...parts);
  const bcols = [
    ["", (r) => r.name], ["Distance", (r) => `${dist(r.km, 1)} ${unit}`], ["Time", (r) => `${r.minutes} min`],
    ["Energy", (r) => r.kwh != null ? `${r.kwh} kWh` : "—"], ["Share", (r) => r.share != null ? `${r.share}%` : "—"],
    ["Efficiency", (r) => effLabel(r.kwh_per_100km)],
  ];
  table(tb1, bcols, d.bands, "No speed data.");
  table(tb2, bcols, [{ name: "Electric only", ...d.ev }, { name: "Engine running", ...d.engine }].filter((x) => x.minutes), "No data.");
}
function drawTripChart(cv, pts) {
  tripChart?.destroy();
  const c = chartColors();
  const font = { family: getComputedStyle(document.body).fontFamily, size: 11 };
  const xs = (i) => pts[i][0] * 1000;
  tripChart = new Chart(cv, {
    type: "line",
    data: { datasets: [
      { label: "Battery %", data: pts.map((p) => ({ x: p[0] * 1000, y: p[1] })), borderColor: c.accent, pointRadius: 0, borderWidth: 2, yAxisID: "y" },
      { label: "Speed km/h", data: pts.map((p) => ({ x: p[0] * 1000, y: p[2] })), borderColor: c.fg, pointRadius: 0, borderWidth: 1.5, borderDash: [4, 3], yAxisID: "y2" },
      { label: "Power kW", data: pts.map((p) => ({ x: p[0] * 1000, y: p[3] })), borderColor: getComputedStyle(document.documentElement).getPropertyValue("--warn").trim(), pointRadius: 0, borderWidth: 1.5, yAxisID: "y2" },
    ] },
    options: {
      maintainAspectRatio: false, animation: false, parsing: false, interaction: { mode: "index", intersect: false },
      plugins: { legend: { labels: { color: c.fg, font, boxWidth: 12 } }, tooltip: { callbacks: { title: (i) => new Date(i[0].parsed.x).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) } } },
      scales: {
        x: { type: "linear", min: xs(0), max: xs(pts.length - 1), ticks: { color: c.fg, font, maxTicksLimit: 5, callback: (v) => new Date(v).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) }, grid: { display: false } },
        y: { position: "left", ticks: { color: c.fg, font, callback: (v) => `${v}%` }, grid: { color: c.line } },
        y2: { position: "right", ticks: { color: c.fg, font }, grid: { display: false } },
      },
    },
  });
}
$("#trip-close").addEventListener("click", () => $("#trip-dlg").close());
$("#trip-dlg").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });
$("#trip-dlg").addEventListener("close", () => { tripChart?.destroy(); tripChart = null; });

// ───────── health ─────────
let healthData = null;
function parkCard(p) {
  const box = el("article", "park");
  const top = el("div", "park-top");
  top.append(el("span", "park-when", `${when(p.start)} → ${p.ongoing ? "now (still parked)" : when(p.end)}`));
  const rate = el("span", `pill ${p.rating === "normal" ? "ok" : "warn"}`, `${p.soc_lost}% lost · ${p.hours} h`);
  top.appendChild(rate);
  box.appendChild(top);
  const tot = Math.max(0.0001, p.soc_lost);
  const bar = el("div", "bar");
  const b1 = el("i", "b-awake"); b1.style.width = `${(p.awake_soc / tot) * 100}%`;
  const b2 = el("i", "b-asleep"); b2.style.width = `${(p.asleep_soc / tot) * 100}%`;
  bar.append(b1, b2);
  const lg = el("div", "legend");
  const l1 = el("span", null, `Awake ${p.awake_soc}%`); l1.style.setProperty("--c", "var(--warn)");
  const l2 = el("span", null, `Asleep ${p.asleep_soc}% (${p.asleep_pct_per_day}%/day)`); l2.style.setProperty("--c", "var(--accent)");
  lg.append(l1, l2);
  box.append(bar, lg, el("p", null, p.summary));
  const facts = [];
  if (p.locked != null) facts.push(p.locked ? "locked" : "NOT locked");
  if (p.windows_open?.length) facts.push(`open: ${p.windows_open.join(", ")}`);
  if (p.wakes) facts.push(`${p.wakes} push wake-up${p.wakes > 1 ? "s" : ""}`);
  if (p.commands?.length) facts.push(`commands: ${p.commands.join(", ")}`);
  if (p.lat != null && p.lon != null) facts.push(`at ${Number(p.lat).toFixed(4)}, ${Number(p.lon).toFixed(4)}`);
  if (facts.length) box.appendChild(el("p", "muted xs", facts.join(" · ")));
  const det = el("details");
  det.appendChild(el("summary", null, "Likely causes"));
  const ul = el("ul");
  p.awake.forEach((w) => ul.appendChild(el("li", null, `${new Date(w.start * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })}, ${w.minutes} min awake, ${w.soc_lost}%: ${w.cause}`)));
  (p.causes.find((c) => c.kind === "asleep")?.why || []).forEach((x) => ul.appendChild(el("li", null, x)));
  if (!ul.children.length) ul.appendChild(el("li", null, "Nothing lost that the readings can show."));
  det.append(ul, el("p", "muted xs", p.precision));
  box.appendChild(det);
  return box;
}
function renderChanges() {
  if (!healthData) return;
  const only = $("#hx-faults").checked;
  const rows = healthData.changes.filter((c) => !only || c.fault);
  table($("#hx-table"), [
    ["When", (r) => when(r.ts)], ["Field", (r) => r.label], ["From", (r) => r.prev ?? "", "mono"], ["To", (r) => r.value ?? "", "mono"],
    ["Via", (r) => (r.source === "push" ? "push" : "read")],
  ], rows, only ? "No warning flag has changed yet." : "No changes logged yet. They appear as the car reports them.", 25);
}
async function loadHealth() {
  let h;
  try { h = await api("/api/health?days=30"); } catch (e) { toast(e.message, { type: "error" }); return; }
  healthData = h;
  const active = h.flags.filter((f) => f.active);
  const sum = $("#hf-sum"); sum.replaceChildren();
  const pill = el("span", `pill ${active.length ? "warn" : "ok"}`);
  pill.append(icon(active.length ? "alert" : "check-circle"), el("span", null, active.length ? `${active.length} flag${active.length > 1 ? "s" : ""} set` : (h.flags.length ? "No flags set" : "No flags reported yet")));
  sum.appendChild(pill);
  table($("#hf-table"), [
    ["Flag", (r) => r.label], ["Value", (r) => r.value, "mono"], ["", (r) => (r.active ? "set" : "clear"), (r) => (r.active ? "badc" : "okc")],
  ], [...active, ...h.flags.filter((f) => !f.active)], "The car hasn't sent any warning fields yet. Press Read on a woken car.");

  const tl = $("#ht-list"); tl.replaceChildren();
  if (!h.temps.length) kvRow(tl, "Nothing reported", "—");
  h.temps.forEach((t) => kvRow(tl, t.label, t.value != null ? `${t.value} °C` : "—"));

  const cl = $("#hc-list"); cl.replaceChildren();
  kvRow(cl, "Car online", h.connection.online == null ? "—" : h.connection.online ? "Yes" : "No (asleep)");
  kvRow(cl, "Push channel", h.connection.mqtt ? "Connected" : "Disconnected");
  kvRow(cl, "Last push from car", h.connection.last_push ? ago(h.connection.last_push) : "—");
  kvRow(cl, "Last cloud read", h.connection.last_read ? ago(h.connection.last_read) : "—");
  kvRow(cl, "Wake-ups (7 days)", String(h.wakes_7d));

  const pl = $("#hp-list"); pl.replaceChildren();
  if (!h.parked.length) pl.appendChild(el("p", "muted", "Nothing to explain yet. This fills in once the car has been parked for an hour or more between two readings with the car awake."));
  h.parked.slice(0, 15).forEach((p) => pl.appendChild(parkCard(p)));

  table($("#he-table"), [
    ["When", (r) => when(r.ts)], ["Command", (r) => r.name], ["Code", (r) => r.code || "—", "mono"],
    ["Meaning", (r) => r.meaning || "", "wrap"], ["Detail", (r) => r.detail || "", "wrap"],
  ], h.errors, "No failed commands.", 10);
  renderChanges();
  loadInbox(false);

  const g = $("#ha-grid");
  if (!g.children.length) {
    h.explore.forEach((x) => {
      const b = el("button", "btn"); b.type = "button";
      b.append(el("span", null, x.label), el("small", "mono", x.path));
      b.addEventListener("click", () => runExplore(b, x));
      g.appendChild(b);
    });
  }
}
async function loadInbox(force) {
  const b = $("#hm-reload"); b.disabled = true;
  try {
    const r = await api(`/api/inbox${force ? "?force=true" : ""}`);
    setText("#hm-unread", r.unread != null ? `${r.unread} unread` : "");
    table($("#hm-table"), [
      ["When", (m) => (m.ts ? when(m.ts) : "—")], ["Message", (m) => m.title || "—", "wrap"],
      ["Detail", (m) => m.text || "", "wrap"], ["Type", (m) => (m.type != null ? String(m.type) : ""), "mono"],
    ], r.messages, r.ok ? "No messages from the car." : r.detail, 15);
  } catch (e) { toast(e.message, { type: "error" }); }
  finally { b.disabled = false; }
}
$("#hm-reload").addEventListener("click", () => loadInbox(true));
async function runExplore(btn, x) {
  $$("#ha-grid .btn").forEach((b) => (b.disabled = true)); btn.classList.add("pending");
  try {
    const r = await post(`/api/explore/${x.key}`);
    $("#ha-out").hidden = false;
    setText("#ha-meta", `${r.label} · HTTP ${r.status}${r.code != null ? ` · code ${r.code}` : ""}${r.meaning ? ` (${r.meaning})` : ""} · ${r.ms} ms`);
    setText("#ha-json", JSON.stringify(r.response, null, 2));
  } catch (e) { toast(e.message, { type: "error" }); }
  finally { $$("#ha-grid .btn").forEach((b) => (b.disabled = false)); btn.classList.remove("pending"); }
}
$("#health-reload").addEventListener("click", loadHealth);
$("#hx-faults").addEventListener("change", renderChanges);
$("#ha-wake").addEventListener("click", async (e) => {
  const b = e.currentTarget;
  if (!(await confirmBox("Wake the car by SMS? It acts on the car, uses a little 12 V battery, and Jaecoo limits how often it can be sent.", "Wake it"))) return;
  b.disabled = true;
  try { const r = await post("/api/wake"); toast(r.message); setTimeout(refresh, 3000); }
  catch (err) { toast(err.message, { type: "error" }); }
  finally { setTimeout(() => (b.disabled = false), 30000); }
});

// ───────── boot ─────────
let timer;
async function boot() {
  await refresh();
  showTab(location.hash.slice(1) || "overview", true);
  clearInterval(timer);
  timer = setInterval(() => { if (!document.hidden) refresh(); }, 20000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden && !$("#app").hidden) refresh(); });
(async () => {
  try { await api("/api/status"); showApp(); boot(); } catch { showLogin(); }
})();
