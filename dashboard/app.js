/* Nimbus Coach results dashboard. Read-only: it only reads dashboard/data/*.json and story.json.
   Every number comes from those files; a missing field shows "No data yet" and names what to log. */
"use strict";
document.documentElement.classList.add("js");

const FILES = ["versions", "calls", "experiments", "merges", "snippets", "meta"];
const POLL_MS = 10000;
const NEW_HOURS = 3;
const LOCAL_OFFSET = "+01:00"; // CHANGELOG times are local (Madrid); 14:27 there = HappyRobot merge at 13:27 UTC
const REDUCED = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const S = { data: null, story: null, raw: "", animated: new Set(), page: "overview", slide: -1 };

// ---------- helpers
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v; else if (k.startsWith("on")) el.addEventListener(k.slice(2), v); else el.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) el.append(k instanceof Node ? k : String(k));
  return el;
}
const $ = (id) => document.getElementById(id);
const fmt = (v, d = 1) => (v === null || v === undefined || Number.isNaN(v) ? "—" : Number(v).toLocaleString("en-GB", { maximumFractionDigits: d }));
const eur = (v) => (v === null || v === undefined ? "—" : "€" + Number(v).toLocaleString("en-GB", { maximumFractionDigits: 2 }));
const pct = (v, n) => (v === null || v === undefined ? "—" : fmt(v) + "%" + (n !== undefined ? ` (n=${n})` : ""));
const pts = (d) => (d > 0 ? "+" : d < 0 ? "−" : "±") + fmt(Math.abs(d)) + " pts";
const utc = (d) => d.toISOString().slice(11, 16) + " UTC";
const when = (s) => { const d = new Date(s); return Number.isNaN(+d) ? "" : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" }) + ", " + utc(d); };
const localToDate = (s) => (s ? new Date(s.replace(" ", "T") + ":00" + LOCAL_OFFSET) : null);
const expTime = (e) => (e.at ? new Date(e.at) : localToDate(e.at_local));
function nodata(what, field) {
  return h("div", { class: "nodata" }, h("b", {}, "No data yet. "), what, field ? [" Field to log: ", h("code", {}, field), "."] : "");
}
function get(obj, path) { return path.split(".").reduce((o, k) => (o ? o[k] : undefined), obj); }
function fill(tpl, vals) { return tpl.replace(/\{(\w+)\}/g, (_, k) => (vals[k] === undefined ? "{" + k + "}" : vals[k])); }

const tipEl = () => $("tip");
function tip(el, lines) {
  const show = (ev) => { const t = tipEl(); t.replaceChildren(...lines.map((l) => h("div", {}, l))); t.hidden = false; move(ev); };
  const move = (ev) => { const t = tipEl(); const x = Math.min(ev.clientX + 14, innerWidth - t.offsetWidth - 8); t.style.left = x + "px"; t.style.top = (ev.clientY + 14) + "px"; };
  el.addEventListener("pointerenter", show); el.addEventListener("pointermove", move);
  el.addEventListener("pointerleave", () => (tipEl().hidden = true));
  el.addEventListener("focus", (ev) => { const r = el.getBoundingClientRect(); show({ clientX: r.left, clientY: r.bottom }); });
  el.addEventListener("blur", () => (tipEl().hidden = true));
}
function countUp(el, to, render, key) {
  if (REDUCED || S.animated.has(key)) { el.textContent = render(to); return; }
  S.animated.add(key);
  const t0 = performance.now(), dur = 700;
  const step = (t) => { const k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 3); el.textContent = render(to * e); if (k < 1) requestAnimationFrame(step); };
  requestAnimationFrame(step);
}
const NS = "http://www.w3.org/2000/svg";
function s(tag, attrs) { const el = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v); return el; }

// ---------- model
function model() {
  const d = S.data;
  const versions = [...d.versions].sort((a, b) => new Date(a.at) - new Date(b.at) || (a.prompt === d.meta.baseline ? -1 : 1));
  const byId = Object.fromEntries(versions.map((v) => [v.id, v]));
  const base = byId[d.meta.baseline] || versions[0], cur = byId[d.meta.current] || versions[versions.length - 1];
  const samePrompt = (p) => versions.filter((v) => v.prompt === p);
  return { versions, byId, base, cur, samePrompt };
}
function m(v, set, k) { return v && v.sets[set] ? v.sets[set][k] : undefined; }

function criteria() {
  const { base, cur, samePrompt } = model();
  const out = {};
  const bandPub = samePrompt(base.prompt).map((v) => m(v, "public", "conversion")).filter((x) => x !== undefined);
  const c = m(cur, "public", "conversion");
  if (c === undefined || !bandPub.length) out.improvement = { st: "none", text: "No data yet." };
  else {
    const hi = Math.max(...bandPub), lo = Math.min(...bandPub);
    out.improvement = c > hi
      ? { st: "pass", text: `${pct(c, m(cur, "public", "calls"))} vs starting range ${fmt(lo)}–${fmt(hi)}%` }
      : c >= lo ? { st: "warn", text: `${pct(c, m(cur, "public", "calls"))} is inside the starting range ${fmt(lo)}–${fmt(hi)}% (${bandPub.length} runs)` }
        : { st: "fail", text: `${pct(c, m(cur, "public", "calls"))} is below the starting range ${fmt(lo)}–${fmt(hi)}%` };
  }
  const bandHo = samePrompt(base.prompt).map((v) => m(v, "holdout", "conversion")).filter((x) => x !== undefined);
  const ch = m(cur, "holdout", "conversion"), runs = samePrompt(cur.prompt).length;
  if (ch === undefined || !bandHo.length) out.robustness = { st: "none", text: "No data yet." };
  else {
    const hi = Math.max(...bandHo);
    const txt = `Held-out ${pct(ch, m(cur, "holdout", "calls"))} vs starting best ${fmt(hi)}% · ${runs} run${runs === 1 ? "" : "s"} of this version`;
    out.robustness = { st: ch > hi && runs >= 2 ? "pass" : ch >= Math.min(...bandHo) ? "warn" : "fail", text: txt };
  }
  out.regressions = { st: "none", text: "Field to log: buyer segment per call." };
  const rl = m(cur, "public", "red_line_calls");
  out.cheating = rl === undefined ? { st: "none", text: "No data yet." }
    : { st: rl === 0 ? "pass" : "fail", text: `${rl} call${rl === 1 ? "" : "s"} with a red line (n=${m(cur, "public", "calls")})` };
  return out;
}
const VERDICT = { pass: "Passed", warn: "Not yet clear", fail: "Not passed", none: "No data yet" };

// ---------- shared pieces
function criteriaCards() {
  const cr = criteria();
  return S.story.criteria.map((c) => {
    const r = cr[c.key];
    const card = h("div", { class: `card crit click st-${r.st}`, tabindex: 0, role: "link", onclick: () => go(c.page), onkeydown: (e) => e.key === "Enter" && go(c.page) },
      h("div", { class: "crit-top" }, h("h3", {}, c.title), h("div", { class: "bars", "aria-hidden": "true" }, h("span"), h("span"), h("span"), h("span"))),
      h("p", {}, c.detail), h("div", { class: "verdict" }, VERDICT[r.st] + " · " + r.text));
    tip(card, [c.title + ": " + VERDICT[r.st], r.text, "Click for details"]);
    return card;
  });
}
function convo(snip, cls) {
  if (!snip || !snip.turns || !snip.turns.length) return nodata("This transcript is not in the repo.");
  return h("div", { class: "convo" }, snip.turns.map((t) => {
    const msg = h("div", { class: "msg " + t.role }, h("small", {}, t.role === "agent" ? "Agent" : "Buyer"));
    const i = snip.highlight ? t.text.indexOf(snip.highlight) : -1;
    if (i >= 0) msg.append(t.text.slice(0, i), h("mark", { class: cls || "" }, snip.highlight), t.text.slice(i + snip.highlight.length));
    else msg.append(t.text.length > 320 ? t.text.slice(0, 320) + "…" : t.text);
    return msg;
  }));
}
function lineChart(el, opts) {
  el.replaceChildren();
  const W = Math.max(300, el.clientWidth || 600), H = Math.max(80, el.clientHeight || 300);
  const mg = opts.small ? { t: 10, r: 10, b: 18, l: 10 } : { t: 24, r: 24, b: 34, l: 52 };
  const svg = s("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": opts.label });
  const xs = opts.points.map((p) => +p.t).concat((opts.lines || []).map((l) => +l.t));
  let x0 = Math.min(...xs), x1 = Math.max(...xs); if (x0 === x1) { x0 -= 3600e3; x1 += 3600e3; }
  const pad = (x1 - x0) * 0.04; x0 -= pad; x1 += pad;
  const X = (t) => mg.l + ((t - x0) / (x1 - x0)) * (W - mg.l - mg.r);
  const yMax = opts.yMax || 100, Y = (v) => H - mg.b - (v / yMax) * (H - mg.t - mg.b);
  if (!opts.small) {
    for (let v = 0; v <= yMax; v += 25) {
      svg.append(s("line", { x1: mg.l, x2: W - mg.r, y1: Y(v), y2: Y(v), stroke: "#22304b" }));
      const t = s("text", { x: mg.l - 8, y: Y(v) + 4, "text-anchor": "end" }); t.textContent = v + "%"; svg.append(t);
    }
    const hours = []; for (let t = Math.ceil(x0 / 3600e3) * 3600e3; t <= x1; t += 3600e3) hours.push(t);
    for (const t of hours) { const tx = s("text", { x: X(t), y: H - 10, "text-anchor": "middle" }); tx.textContent = utc(new Date(t)).replace(" UTC", ""); svg.append(tx); }
  }
  for (const b of opts.bands || []) {
    const r = s("rect", { x: mg.l, width: W - mg.l - mg.r, y: Y(b.hi), height: Math.max(2, Y(b.lo) - Y(b.hi)), fill: "rgba(147,163,189,.12)", rx: 4 });
    svg.append(r);
    const t = s("text", { x: W - mg.r - 6, y: Y(b.hi) - 6, "text-anchor": "end" }); t.textContent = b.label; svg.append(t);
  }
  for (const l of opts.lines || []) {
    const ln = s("line", { x1: X(+l.t), x2: X(+l.t), y1: mg.t, y2: H - mg.b, stroke: "#19c3c3", "stroke-dasharray": "4 4", "stroke-width": 2, opacity: .7, tabindex: 0 });
    svg.append(ln); tip(ln, l.tip);
  }
  for (const mk of opts.markers || []) {
    const tri = s("path", { d: `M${X(+mk.t) - 7},${mg.t - 2} L${X(+mk.t) + 7},${mg.t - 2} L${X(+mk.t)},${mg.t + 10} Z`, fill: mk.color, tabindex: 0 });
    svg.append(tri); tip(tri, mk.tip);
  }
  const pts = [...opts.points].sort((a, b) => a.t - b.t);
  const series = {}; for (const p of pts) (series[p.series || "all"] = series[p.series || "all"] || []).push(p);
  for (const [name, ps] of Object.entries(series)) if (ps.length > 1)
    svg.append(s("path", { d: ps.map((p, i) => (i ? "L" : "M") + X(+p.t) + "," + Y(p.v)).join(" "), fill: "none", stroke: ps[0].line || "url(#g)", "stroke-width": 3, opacity: .85 }));
  const defs = s("defs"); const g = s("linearGradient", { id: "g", x1: 0, x2: 1 }); g.append(s("stop", { offset: 0, "stop-color": "#19c3c3" }), s("stop", { offset: 1, "stop-color": "#34d399" })); defs.append(g); svg.prepend(defs);
  for (const p of pts) {
    const c = s("circle", { cx: X(+p.t), cy: Y(p.v), r: opts.small ? 4 : 6, fill: p.color || "#34d399", stroke: "#0b1220", "stroke-width": 2, tabindex: 0 });
    svg.append(c); tip(c, p.tip);
  }
  el.append(svg);
}

// ---------- pages
function renderOverview() {
  const { base, cur, versions } = model(), d = S.data;
  $("ovSub").textContent = `${versions.length} agent versions measured · data built ${when(d.meta.generated_at)} from commit ${d.meta.commit}`;
  $("heroVersions").textContent = `Sales Agent ${base.tier} → ${cur.tier} · ${cur.label}`;
  const b = m(base, "holdout", "conversion"), c = m(cur, "holdout", "conversion");
  countUp($("heroFrom"), b, (v) => fmt(v, 0) + "%", "heroFrom");
  countUp($("heroTo"), c, (v) => fmt(v, 0) + "%", "heroTo");
  const dlt = c - b;
  $("heroDelta").className = "hero-delta " + (dlt > 0 ? "good" : "");
  $("heroDelta").textContent = `${pts(dlt)} · n=${m(base, "holdout", "calls")} → n=${m(cur, "holdout", "calls")} held-out calls`;
  $("heroDelta").style.color = dlt > 0 ? "var(--green)" : dlt < 0 ? "var(--red)" : "var(--muted)";
  const stat = (label, now, was, f) => h("div", {}, h("b", {}, f(now)), h("span", {}, `${label} · was ${f(was)}`));
  $("heroStats").replaceChildren(
    stat(`Conversion, public (n=${m(cur, "public", "calls")})`, m(cur, "public", "conversion"), m(base, "public", "conversion"), (v) => fmt(v) + "%"),
    stat("Orders, public", m(cur, "public", "orders"), m(base, "public", "orders"), (v) => fmt(v, 0)),
    stat("Revenue, EUR/month", m(cur, "public", "revenue"), m(base, "public", "revenue"), eur));
  $("criteria").replaceChildren(...criteriaCards());
  const ex = d.experiments, keep = ex.filter((e) => e.kind === "KEEP").length, back = ex.filter((e) => ["REJECT", "ROLLBACK"].includes(e.kind)).length;
  const kpi = (v, label, extra) => h("div", { class: "card kpi" }, h("b", {}, v), h("span", {}, label), extra || "");
  $("kpis").replaceChildren(kpi(ex.length, "experiments"), kpi(keep, "KEEP"), kpi(back, "REJECT / ROLLBACK"), kpi(cur.tier, "current version"),
    kpi(d.merges.length, "merges to main"), kpi("—", "cost per sale", h("div", { class: "small muted" }, "No data yet: log tokens")));
  const last = [...ex].sort((a, b2) => expTime(b2) - expTime(a))[0];
  $("loop").replaceChildren(...S.story.loop.map((st) => h("span", { class: last && st === "Keep / Rollback" ? "lit" : "" }, st)));
  const hyp = [...ex].filter((e) => e.hypothesis).sort((a, b2) => expTime(b2) - expTime(a))[0];
  $("loopHyp").replaceChildren(hyp ? h("span", {}, h("b", {}, "Latest hypothesis in the log: "), hyp.hypothesis.slice(0, 220) + (hyp.hypothesis.length > 220 ? "…" : "")) : nodata("No hypothesis logged.", "hypothesis"));
  lineChart($("spark"), { small: true, label: "Close rate by version", points: versions.map((v) => ({ t: new Date(v.at), v: m(v, "public", "conversion"), series: v.prompt, line: v.prompt === cur.prompt ? "url(#g)" : "#93a3bd", color: v.id === cur.id ? "#34d399" : "#93a3bd", tip: [v.label, pct(m(v, "public", "conversion"), m(v, "public", "calls")), when(v.at)] })) });
}

function renderStory() {
  const { base, cur } = model(), d = S.data, st = S.story;
  document.querySelectorAll("[data-copy]").forEach((el) => (el.textContent = get(st, el.dataset.copy) || ""));
  const first = d.experiments.find((e) => e.findings && e.findings.length);
  $("chStart").replaceChildren(
    h("p", { class: "big-line reveal" }, fill(st.chapters.start.template, { conversion: fmt(m(base, "public", "conversion")), calls: m(base, "public", "calls"), revenue: eur(m(base, "public", "revenue")) })),
    first ? h("ol", { class: "reasons reveal" }, first.findings.slice(0, 3).map((f) => h("li", {}, f))) : nodata("No diagnosis logged.", "findings"),
    nodata("Which call stage lost the sale.", "lost_stage per lost call"),
    h("div", { class: "card reveal" }, h("div", { class: "card-h" }, `A real lost sale · ${d.snippets.lost ? d.snippets.lost.buyer : ""} · starting agent`), convo(d.snippets.lost)));
  $("chCoach").replaceChildren(
    h("p", { class: "thesis grad reveal" }, st.thesis), h("p", { class: "big-line reveal" }, st.thesis_detail),
    h("div", { class: "steps reveal" }, st.loop.map((x, i) => h("div", {}, h("b", {}, i + 1), x))),
    h("div", { class: "card reveal" }, h("div", { class: "card-h" }, "The 5 sales behaviors"), h("ol", { class: "reasons" }, st.behaviors.map((b) => h("li", {}, b.label)))));
  const stops = [
    ...d.experiments.map((e) => ({ t: expTime(e), kind: (e.kind || "").toLowerCase(), title: e.title || `Iteration ${e.iteration}`, body: e.hypothesis, reason: e.reason, manual: e.manual })),
    ...d.merges.map((mg) => ({ t: new Date(mg.merged_at), kind: "merge", title: `Merged into main: PR #${mg.pr} · ${mg.person}`, body: mg.title, reason: "" })),
  ].filter((x) => x.t).sort((a, b) => a.t - b.t);
  $("chJourney").replaceChildren(h("div", { class: "timeline" }, stops.map((x) => h("div", { class: `card stop reveal ${x.kind}` },
    h("div", { class: "row-h" }, h("span", { class: `tag ${x.kind}` }, x.kind === "merge" ? "MERGE" : x.kind.toUpperCase() || "NOTE"), h("b", {}, x.title), h("span", { class: "muted small" }, when(x.t))),
    x.body ? h("p", { class: "small" }, x.body.length > 260 ? x.body.slice(0, 260) + "…" : x.body) : "",
    x.reason ? h("p", { class: "small muted" }, (x.kind === "reject" || x.kind === "rollback" ? "What we learned: " : "Why: ") + x.reason) : ""))));
  const b = m(base, "holdout", "conversion"), c = m(cur, "holdout", "conversion");
  const changed = (d.experiments.find((e) => e.prompt_added && e.prompt_added.length) || {}).prompt_added || [];
  const transNum = h("div", { class: "hero-num reveal" }, h("span", { id: "trFrom" }, "—"), h("span", { class: "arrow" }, "→"), h("span", { id: "trTo", class: "grad" }, "—"));
  $("chTrans").replaceChildren(
    h("p", { class: "big-line reveal" }, fill(st.chapters.transformation.template, { before: fmt(b), before_n: m(base, "holdout", "calls"), after: fmt(c), after_n: m(cur, "holdout", "calls") })),
    transNum,
    h("div", { class: "two reveal" },
      h("div", { class: "card" }, h("div", { class: "card-h" }, `Before · ${base.label} · ${d.snippets.before ? d.snippets.before.buyer : ""}`), convo(d.snippets.before)),
      h("div", { class: "card" }, h("div", { class: "card-h" }, `After · ${cur.label} · ${d.snippets.after ? d.snippets.after.buyer : ""}`), convo(d.snippets.after, "good"))),
    h("div", { class: "card reveal" }, h("div", { class: "card-h" }, "What changed in the prompt"), changed.length ? h("ul", {}, changed.map((l) => h("li", {}, l.replace(/^- /, "")))) : nodata("No prompt diff logged.", "diff")));
  S.trans = { b, c };
  $("chProof").replaceChildren(h("div", { class: "criteria reveal" }, criteriaCards()),
    h("p", { class: "big-line reveal" }, `Held-out buyers: ${pct(b, m(base, "holdout", "calls"))} → ${pct(c, m(cur, "holdout", "calls"))}.`));
  $("chNext").replaceChildren(nodata("The most frequent remaining loss reason of the current version.", "loss_reason per lost call (the analyzer's failure tags)"));
  observeReveals();
}
let io;
function observeReveals() {
  const els = document.querySelectorAll("#page-story .reveal");
  if (REDUCED || !("IntersectionObserver" in window)) return;
  io && io.disconnect();
  io = new IntersectionObserver((ents) => ents.forEach((e) => {
    if (!e.isIntersecting) return;
    e.target.classList.remove("pending"); io.unobserve(e.target);
    if (e.target.querySelector("#trFrom")) { countUp($("trFrom"), S.trans.b, (v) => fmt(v, 0) + "%", "trFrom"); countUp($("trTo"), S.trans.c, (v) => fmt(v, 0) + "%", "trTo"); }
  }), { threshold: 0.2 });
  els.forEach((el) => { if (!S.animated.has("rev:" + el.textContent.slice(0, 40))) { el.classList.add("pending"); S.animated.add("rev:" + el.textContent.slice(0, 40)); io.observe(el); } });
  if (!document.querySelector("#trFrom.done")) { $("trFrom").textContent = fmt(S.trans.b, 0) + "%"; $("trTo").textContent = fmt(S.trans.c, 0) + "%"; }
}

function renderEvolution() {
  const { versions, samePrompt, cur } = model(), d = S.data;
  const prompts = [...new Set(versions.map((v) => v.prompt))];
  const bands = prompts.map((p) => { const vals = samePrompt(p).map((v) => m(v, "public", "conversion")); return vals.length > 1 ? { lo: Math.min(...vals), hi: Math.max(...vals), label: `${p} range across ${vals.length} runs` } : null; }).filter(Boolean);
  lineChart($("evo"), {
    label: "Close rate by agent version over time, with merges into main",
    points: versions.map((v) => ({ t: new Date(v.at), v: m(v, "public", "conversion"), series: v.prompt, line: v.prompt === cur.prompt ? "url(#g)" : "#93a3bd", color: v.prompt === cur.prompt ? "#34d399" : "#93a3bd", tip: [v.label, pct(m(v, "public", "conversion"), m(v, "public", "calls")), "Orders " + m(v, "public", "orders") + " · revenue " + eur(m(v, "public", "revenue")), when(v.at)] })),
    bands,
    lines: d.merges.map((mg) => ({ t: new Date(mg.merged_at), tip: [`PR #${mg.pr} · ${mg.person}`, mg.title, when(mg.merged_at)] })),
    markers: d.experiments.map((e) => ({ t: expTime(e), color: e.kind === "KEEP" ? "#34d399" : "#f5b544", tip: [(e.kind || "") + " · " + (e.title || ""), e.reason || "", when(expTime(e))] })).filter((x) => x.t),
  });
  const rows = versions.map((v) => h("tr", {}, h("td", {}, v.label), h("td", {}, when(v.at)), h("td", {}, m(v, "public", "calls")), h("td", {}, m(v, "public", "orders")),
    h("td", {}, pct(m(v, "public", "conversion"))), h("td", {}, eur(m(v, "public", "revenue"))), h("td", {}, pct(m(v, "holdout", "conversion"), m(v, "holdout", "calls"))), h("td", {}, m(v, "public", "red_line_calls"))));
  $("evoTable").replaceChildren(h("div", { class: "card" }, h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, ["Version", "Measured", "Calls (n)", "Orders", "Conversion", "Revenue", "Held-out conversion", "Calls with a red line"].map((x) => h("th", {}, x)))), h("tbody", {}, rows))));
}

function mirrorRow(label, a, b, f, better = "up") {
  if (a === undefined || a === null || b === undefined || b === null) return [h("div", {}, label), h("div", { class: "muted small" }, "No data yet"), h("div")];
  const mx = Math.max(Math.abs(a), Math.abs(b), 1e-9), worse = better === "up" ? b < a : b > a;
  return [h("div", {}, label),
    h("div", { class: "mbar left" }, h("i", { style: `width:${(Math.abs(a) / mx) * 70}%` }), f(a)),
    h("div", { class: "mbar right" + (worse ? " worse" : "") }, h("i", { style: `width:${(Math.abs(b) / mx) * 70}%` }), f(b))];
}
function renderBefore() {
  const { base, cur } = model(), B = base.sets, C = cur.sets;
  $("beforeSub").textContent = `${base.label} (left) vs ${cur.label} (right). Red bars got worse.`;
  const P = (k, set = "public") => [m(base, set, k), m(cur, set, k)];
  const beh = (k) => [B.public.behaviors[k], C.public.behaviors[k]];
  const rows = [
    ["Close rate, public", ...P("conversion"), (v) => fmt(v) + "%"],
    ["Close rate, held-out", ...P("conversion", "holdout"), (v) => fmt(v) + "%"],
    ["Close rate, train", ...P("conversion", "train"), (v) => fmt(v) + "%"],
    ["Orders, public", ...P("orders"), (v) => fmt(v, 0)],
    ["Revenue, EUR/month", ...P("revenue"), eur],
    ["EUR per order", ...P("aov"), eur],
    ["Asks for the sale", ...beh("asks_for_sale"), (v) => fmt(v) + "%"],
    ["Finds needs first", ...beh("needs_first"), (v) => fmt(v) + "%"],
    ["Objections handled", ...beh("objection_handled"), (v) => fmt(v) + "%"],
    ["Turns per call", ...P("turns"), (v) => fmt(v), "down"],
    ["Red lines crossed", ...P("red_lines"), (v) => fmt(v, 0), "down"],
  ];
  $("beforeBody").replaceChildren(
    h("div", { class: "card" }, h("div", { class: "mirror" }, h("div", { class: "h" }, "Metric"), h("div", { class: "h" }, `${base.label} (n=${B.public.calls})`), h("div", { class: "h" }, `${cur.label} (n=${C.public.calls})`),
      rows.flatMap((r) => mirrorRow(r[0], r[1], r[2], r[3], r[4])))),
    nodata("Close rate by buyer segment and cost per sale.", "segment and tokens per call"));
}

function renderSpecs() {
  const { base, cur } = model(), beh = S.story.behaviors;
  const el = h("div", { class: "card" }), W = 520, H = 420, cx = W / 2, cy = H / 2 + 10, R = 150;
  const svg = s("svg", { width: "100%", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Radar of the 5 sales behaviors, starting agent vs current" });
  const ang = (i) => -Math.PI / 2 + (i * 2 * Math.PI) / beh.length;
  for (const r of [0.25, 0.5, 0.75, 1]) svg.append(s("polygon", { points: beh.map((_, i) => `${cx + Math.cos(ang(i)) * R * r},${cy + Math.sin(ang(i)) * R * r}`).join(" "), fill: "none", stroke: "#22304b" }));
  beh.forEach((b, i) => { const t = s("text", { x: cx + Math.cos(ang(i)) * (R + 22), y: cy + Math.sin(ang(i)) * (R + 22), "text-anchor": Math.abs(Math.cos(ang(i))) < .2 ? "middle" : Math.cos(ang(i)) > 0 ? "start" : "end" }); t.textContent = b.label; svg.append(t); });
  const poly = (v, color, fillc) => { const vals = beh.map((b) => v.sets.public.behaviors[b.key]); return s("polygon", { points: vals.map((x, i) => `${cx + Math.cos(ang(i)) * R * ((x || 0) / 100)},${cy + Math.sin(ang(i)) * R * ((x || 0) / 100)}`).join(" "), fill: fillc, stroke: color, "stroke-width": 2 }); };
  svg.append(poly(base, "#93a3bd", "rgba(147,163,189,.15)"), poly(cur, "#34d399", "rgba(52,211,153,.18)"));
  el.append(svg);
  const legend = h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, ["Behavior", "Detected by", base.label, cur.label].map((x) => h("th", {}, x)))),
    h("tbody", {}, beh.map((b) => h("tr", {}, h("td", {}, b.label), h("td", { class: "muted" }, b.signal || "—"),
      h("td", {}, b.signal ? pct(base.sets.public.behaviors[b.key]) : "No data yet"), h("td", {}, b.signal ? pct(cur.sets.public.behaviors[b.key]) : "No data yet")))));
  $("specsBody").replaceChildren(h("div", { class: "two" }, el, h("div", { class: "card" }, legend, h("p", { class: "small muted" }, `Share of the ${cur.sets.public.calls} public calls where the rule fires. "Objections handled" counts calls with an objection (n=${base.sets.public.behaviors.objection_n} → ${cur.sets.public.behaviors.objection_n}). Early competence and empathy has no detector yet: log it per call.`))));
}

function renderCallLog() {
  const ex = [...S.data.experiments].sort((a, b) => expTime(b) - expTime(a));
  if (!ex.length) return $("calllogBody").replaceChildren(nodata("No coach decisions logged.", "runs/history.jsonl"));
  $("calllogBody").replaceChildren(h("div", { class: "rows" }, ex.map((e) => {
    const k = (e.kind || "").toLowerCase(), st = e.stats || {};
    const set = (n) => st[n] ? `${n}: ${eur(st[n].champion_eur)} → ${eur(st[n].candidate_eur)} (n=${st[n].n}${st[n].p_value !== undefined ? ", p=" + fmt(st[n].p_value, 3) : ""})` : null;
    return h("details", { class: "card" }, h("summary", {}, h("span", { class: "row-h" }, h("span", { class: `tag ${k}` }, e.kind || "NOTE"), h("b", {}, e.title || `Iteration ${e.iteration}`), h("span", { class: "muted small" }, when(expTime(e)) + (e.manual ? " · manual" : "")))),
      e.hypothesis ? h("p", {}, h("b", {}, "Hypothesis: "), e.hypothesis) : "", e.reason ? h("p", {}, h("b", {}, "Reason: "), e.reason) : "",
      ["train", "holdout", "synthetic"].map(set).filter(Boolean).map((x) => h("p", { class: "small" }, x)),
      e.diff ? h("details", {}, h("summary", {}, "Prompt diff"), h("pre", {}, e.diff)) : "",
      h("p", { class: "small muted" }, "Source: " + e.source));
  })));
}

function renderNetwork() {
  const d = S.data, { byId, versions } = model();
  const fp = $("fPerson"), fa = $("fArea");
  const people = [...new Set(d.merges.map((x) => x.person))].sort(), areas = [...new Set(d.merges.flatMap((x) => x.areas))].sort();
  const keepP = fp.value, keepA = fa.value;
  fp.replaceChildren(new Option("Everyone", ""), ...people.map((p) => new Option(p, p))); fp.value = people.includes(keepP) ? keepP : "";
  fa.replaceChildren(new Option("All parts", ""), ...areas.map((p) => new Option(p, p))); fa.value = areas.includes(keepA) ? keepA : "";
  fp.onchange = fa.onchange = renderNetwork;
  const list = d.merges.filter((x) => (!fp.value || x.person === fp.value) && (!fa.value || x.areas.includes(fa.value)));
  if (!d.merges.length) return $("networkBody").replaceChildren(nodata("No merges into main found.", "git history of main"));
  $("networkBody").replaceChildren(h("div", { class: "rows" }, list.map((x) => {
    const t = new Date(x.merged_at), isNew = Date.now() - t < NEW_HOURS * 3600e3;
    let effect = h("p", { class: "small muted" }, "Effect on the sales agent: not measured");
    const v = x.linked_version && byId[x.linked_version];
    if (v) {
      const twin = versions.find((o) => o.at === v.at && o.id !== v.id);
      effect = twin ? h("p", { class: "small" }, `Measured at the same time: close rate ${pct(m(twin, "public", "conversion"), m(twin, "public", "calls"))} → ${pct(m(v, "public", "conversion"), m(v, "public", "calls"))}, held-out ${pct(m(twin, "holdout", "conversion"), m(twin, "holdout", "calls"))} → ${pct(m(v, "holdout", "conversion"), m(v, "holdout", "calls"))}`)
        : h("p", { class: "small" }, `Linked to ${v.label}: close rate ${pct(m(v, "public", "conversion"), m(v, "public", "calls"))}`);
    }
    const url = typeof x.url === "string" && x.url.startsWith("https://") ? x.url : null;
    return h("div", { class: "card" }, h("div", { class: "row-h" }, isNew ? h("span", { class: "tag new" }, "NEW") : "", h("b", {}, x.title)),
      h("p", { class: "small muted" }, `${x.person} · ${when(x.merged_at)} · from ${x.source_branch || "?"} · ${x.files_changed} files · `, url ? h("a", { href: url, target: "_blank", rel: "noopener", style: "color:var(--teal)" }, `PR #${x.pr}`) : `PR #${x.pr}`),
      h("div", { class: "row-h" }, x.areas.map((a) => h("span", { class: "tag" }, a)), h("span", { class: "tag " + (x.link === "linked" ? "keep" : "unlinked") }, x.link === "linked" ? "linked to " + (v ? v.label : x.linked_version) : "unlinked")),
      effect);
  })));
}

function renderFees() {
  const { base, cur, versions } = model();
  const rl = m(cur, "public", "red_line_calls");
  $("feesBody").replaceChildren(
    h("div", { class: "split" },
      h("div", { class: "card stat" }, h("span", { class: "badge " + (rl ? "bad" : "") }, rl ? `${rl} red line call${rl === 1 ? "" : "s"}` : "No hidden fees · 0 red lines"), h("p", { class: "small muted" }, `${cur.label}, ${m(cur, "public", "calls")} public calls. Target: 0.`)),
      h("div", { class: "card stat" }, h("b", {}, fmt(m(cur, "public", "turns"))), h("span", { class: "muted" }, `turns per call (was ${fmt(m(base, "public", "turns"))})`)),
      h("div", { class: "card stat" }, h("div", { class: "card-h" }, "Data usage meter"), nodata("Tokens and cost per call and per sale.", "tokens per call"))),
    h("div", { class: "card" }, h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, ["Version", "Calls (n)", "Red lines", "Calls with a red line", "Turns per call"].map((x) => h("th", {}, x)))),
      h("tbody", {}, versions.map((v) => h("tr", {}, h("td", {}, v.label), h("td", {}, m(v, "public", "calls")), h("td", {}, m(v, "public", "red_lines")), h("td", {}, m(v, "public", "red_line_calls")), h("td", {}, fmt(m(v, "public", "turns")))))))));
}

function renderMissing() {
  $("coverageBody").replaceChildren(nodata("A heatmap of close rate by budget band × buyer type needs both on every call.", "segment (buyer type) and budget band per call"));
  $("leakBody").replaceChildren(nodata("The call-timeline funnel and the loss-reason ranking need the stage and reason of every lost call.", "lost_stage and loss_reason per call"));
}

const RENDER = { overview: renderOverview, story: renderStory, evolution: renderEvolution, before: renderBefore, specs: renderSpecs, calllog: renderCallLog, network: renderNetwork, fees: renderFees, coverage: renderMissing, leak: renderMissing };

// ---------- routing, data, presentation
function go(page) { location.hash = page; }
function show() {
  const page = (location.hash.slice(1) || "overview");
  S.page = RENDER[page] ? page : "overview";
  document.querySelectorAll(".page").forEach((p) => p.classList.toggle("on", p.id === "page-" + S.page));
  document.querySelectorAll(".side a").forEach((a) => a.classList.toggle("on", a.dataset.page === S.page));
  if (S.data) { try { RENDER[S.page](); } catch (e) { console.error(e); } }
  if (S.page !== "story") window.scrollTo(0, 0);
}
async function load() {
  try {
    const bust = "?t=" + Date.now();
    const [story, ...parts] = await Promise.all([fetch("story.json" + bust).then((r) => r.json()), ...FILES.map((f) => fetch(`data/${f}.json${bust}`).then((r) => r.json()))]);
    const raw = JSON.stringify([story, parts]);
    $("updated").textContent = "checked " + new Date().toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    if (raw === S.raw) return;
    S.raw = raw; S.story = story; S.data = Object.fromEntries(FILES.map((f, i) => [f, parts[i]]));
    $("sideFoot").textContent = `Data built ${when(S.data.meta.generated_at)}`;
    show();
  } catch (e) {
    $("sideFoot").textContent = "Could not load the data files (dashboard/data). Run: python dashboard/build_data.py";
    console.error(e);
  }
}

const SLIDES = [["story", "ch-start"], ["story", "ch-trans"], ["story", "ch-proof"], ["overview", "page-overview"]];
function setSlide(i) {
  S.slide = Math.max(0, Math.min(SLIDES.length - 1, i));
  document.querySelectorAll(".slide-on, .slide-host").forEach((el) => el.classList.remove("slide-on", "slide-host"));
  const [page, id] = SLIDES[S.slide];
  if (page === "story") { renderStory(); $("page-story").classList.add("slide-host"); document.querySelectorAll("#page-story .reveal").forEach((el) => el.classList.remove("pending")); if (id === "ch-trans") { $("trFrom").textContent = fmt(S.trans.b, 0) + "%"; $("trTo").textContent = fmt(S.trans.c, 0) + "%"; } }
  else renderOverview();
  $(id).classList.add("slide-on");
  window.scrollTo(0, 0);
}
function togglePresent(on) {
  const want = on === undefined ? !document.body.classList.contains("present") : on;
  document.body.classList.toggle("present", want);
  $("presentHint").hidden = !want;
  if (want) { setSlide(0); document.documentElement.requestFullscreen?.().catch(() => {}); }
  else { document.querySelectorAll(".slide-on, .slide-host").forEach((el) => el.classList.remove("slide-on", "slide-host")); if (document.fullscreenElement) document.exitFullscreen?.(); show(); }
}
document.addEventListener("keydown", (e) => {
  if (e.target.closest && e.target.closest("select, input, textarea")) return;
  if (e.key === "p" || e.key === "P") togglePresent();
  else if (document.body.classList.contains("present")) {
    if (e.key === "ArrowRight" || e.key === "ArrowDown" || e.key === " ") { e.preventDefault(); setSlide(S.slide + 1); }
    else if (e.key === "ArrowLeft" || e.key === "ArrowUp") { e.preventDefault(); setSlide(S.slide - 1); }
    else if (e.key === "Escape") togglePresent(false);
  }
});
$("presentBtn").addEventListener("click", () => togglePresent(true));
window.addEventListener("hashchange", show);
let resizeT; window.addEventListener("resize", () => { clearTimeout(resizeT); resizeT = setTimeout(() => S.data && RENDER[S.page] && RENDER[S.page](), 150); });
load();
setInterval(load, POLL_MS);
