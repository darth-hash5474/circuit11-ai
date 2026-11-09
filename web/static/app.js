// AgentShelf workshop: one state object, re-rendered on every change.
// All user text goes in via textContent (or escaped in figure.js), never as raw HTML.
"use strict";

const $ = (id) => document.getElementById(id);
const STORE_KEY = "agentshelf.build.v1";
const REDUCED = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const STEPS = [
  { id: "base", title: "Pick a base", help: "Every agent starts with a job. You can swap it any time.", kind: "single", source: "bases" },
  { id: "personality", title: "Give it a personality", help: "How should it sound when it talks to your customers?", kind: "single", source: "personalities" },
  { id: "skills", title: "Snap on skills", help: "Pick up to 6. Two are included in the base price.", kind: "multi", source: "skills" },
  { id: "knowledge", title: "Pack its backpack", help: "Teach it about your business: FAQs, policies, prices.", kind: "knowledge" },
  { id: "guardrails", title: "Give it a heart", help: "Rules it must never break. The first two are always on.", kind: "multi", source: "guardrails" },
  { id: "integrations", title: "Put it on the stand", help: "Where it lives and what it connects to. Preview only: nothing is connected yet.", kind: "multi", source: "integrations" },
  { id: "box", title: "Box it up", help: "Review your agent and take it home.", kind: "box" },
];

const NAME_PARTS = {
  adj: ["Sunny", "Swift", "Clever", "Bright", "Steady", "Nimble", "Cosmic", "Cozy", "Trusty", "Zippy"],
  noun: { support: "Helper", sales: "Closer", scheduler: "Planner", tutor: "Coach", ops: "Fixer", researcher: "Scout" },
};

let CAT = null;
let state = null;
let figureKeys = null;
let shownTotal = 0;
let selectedKnowledgeType = "faq";

// ------------------------------------------------------------------ state
function freshState() {
  return {
    step: 0, name: "", base: null, personality: null, skills: [], knowledge: [],
    guardrails: CAT.guardrails.filter((g) => g.default_on || g.locked).map((g) => g.id),
    integrations: [],
  };
}

function sanitize(s) {
  const ids = (key) => new Set(CAT[key].map((x) => x.id));
  const okList = (list, key) => (Array.isArray(list) ? [...new Set(list)].filter((id) => ids(key).has(id)) : []);
  const out = freshState();
  if (!s || typeof s !== "object") return out;
  out.step = Number.isInteger(s.step) ? Math.min(Math.max(s.step, 0), STEPS.length - 1) : 0;
  out.name = typeof s.name === "string" ? s.name.slice(0, 40) : "";
  out.base = ids("bases").has(s.base) ? s.base : null;
  out.personality = ids("personalities").has(s.personality) ? s.personality : null;
  out.skills = okList(s.skills, "skills").slice(0, CAT.pricing.max_skills);
  out.integrations = okList(s.integrations, "integrations");
  out.guardrails = [...new Set([...CAT.guardrails.filter((g) => g.locked).map((g) => g.id), ...okList(s.guardrails, "guardrails")])];
  out.knowledge = Array.isArray(s.knowledge)
    ? s.knowledge.filter((k) => k && ids("knowledge_types").has(k.type)).slice(0, CAT.pricing.max_knowledge)
      .map((k) => ({ type: k.type, label: String(k.label || "").slice(0, 60), text: String(k.text || "").slice(0, 4000) }))
    : [];
  return out;
}

function load() {
  try { return sanitize(JSON.parse(localStorage.getItem(STORE_KEY) || "null")); } catch (_) { return freshState(); }
}

function save() {
  try { localStorage.setItem(STORE_KEY, JSON.stringify(state)); } catch (_) { /* private mode etc. */ }
}

function set(patch, message) {
  state = { ...state, ...patch };
  save();
  render();
  if (message) toast(message);
}

// ------------------------------------------------------------------ derived
const find = (key, id) => CAT[key].find((x) => x.id === id);

function quote() {
  const p = CAT.pricing;
  const lines = [];
  const base = find("bases", state.base);
  if (base) lines.push([`${base.name} base`, base.price_usd]);
  const xs = Math.max(0, state.skills.length - p.included_skills);
  if (xs) lines.push([`${xs} extra skill${xs > 1 ? "s" : ""}`, xs * p.extra_skill_usd]);
  const xk = Math.max(0, state.knowledge.length - p.included_knowledge);
  if (xk) lines.push([`${xk} extra knowledge source${xk > 1 ? "s" : ""}`, xk * p.extra_knowledge_usd]);
  const n = state.integrations.length;
  if (n) lines.push([`${n} integration${n > 1 ? "s" : ""}`, n * p.integration_usd]);
  return { lines, total: lines.reduce((sum, [, usd]) => sum + usd, 0) };
}

function readiness() {
  const locked = CAT.guardrails.filter((g) => g.locked).map((g) => g.id);
  const steps = {
    base: !!state.base, personality: !!state.personality, skills: state.skills.length > 0,
    knowledge: state.knowledge.length > 0, guardrails: locked.every((g) => state.guardrails.includes(g)),
    integrations: state.integrations.length > 0,
  };
  const done = Object.values(steps).filter(Boolean).length;
  return { steps, percent: Math.round((100 * done) / Object.keys(steps).length) };
}

// ------------------------------------------------------------------ rendering
function render() {
  renderSteps();
  renderBin();
  figureKeys = window.renderFigure($("figure"), state, CAT, figureKeys, !REDUCED);
  renderSpec();
}

function renderSteps() {
  const ready = readiness().steps;
  const ol = $("steps");
  ol.replaceChildren(...STEPS.map((step, i) => {
    const li = document.createElement("li");
    const b = document.createElement("button");
    b.type = "button";
    b.className = "step" + (i === state.step ? " current" : "") + (ready[step.id] ? " done" : "");
    if (i === state.step) b.setAttribute("aria-current", "step");
    const num = document.createElement("span");
    num.className = "step-num";
    num.innerHTML = ready[step.id] ? window.icon("check", 14) : String(i + 1);
    const label = document.createElement("span");
    label.className = "step-label";
    label.textContent = step.id === "box" ? "Box it" : step.id[0].toUpperCase() + step.id.slice(1);
    b.append(num, label);
    b.addEventListener("click", () => goTo(i));
    li.append(b);
    return li;
  }));
}

function partCard({ id, name, description, iconName, color, meta, pressed, disabled, metaClass }) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "part-card" + (pressed ? " on" : "") + (disabled ? " locked" : "");
  b.setAttribute("aria-pressed", pressed ? "true" : "false");
  if (disabled) b.setAttribute("aria-disabled", "true");
  b.dataset.id = id;
  if (color) b.style.setProperty("--part", color);
  b.innerHTML = `<span class="studs" aria-hidden="true"><i></i><i></i><i></i></span>
    <span class="part-icon">${window.icon(iconName || "plus", 22)}</span>
    <span class="part-text"><b></b><span class="part-desc"></span></span>
    <span class="part-meta"></span>
    <span class="part-check" aria-hidden="true">${window.icon("check", 14)}</span>`;
  b.querySelector("b").textContent = name;
  b.querySelector(".part-desc").textContent = description;
  const m = b.querySelector(".part-meta");
  m.textContent = meta || "";
  if (metaClass) m.classList.add(metaClass);
  return b;
}

function renderBin() {
  const step = STEPS[state.step];
  $("bin-step").textContent = `Step ${state.step + 1} of ${STEPS.length}`;
  $("bin-title").textContent = step.title;
  $("bin-help").textContent = step.help;
  const box = $("bin-parts");
  box.replaceChildren();
  $("knowledge-form").hidden = step.kind !== "knowledge";
  $("knowledge-list").hidden = step.kind !== "knowledge";
  $("back-btn").disabled = state.step === 0;
  $("next-btn").textContent = state.step === STEPS.length - 2 ? "Box it up" : (step.kind === "box" ? "Open the box" : "Next");

  const base = find("bases", state.base);
  if (step.kind === "single" || step.kind === "multi") {
    CAT[step.source].forEach((item) => {
      let card;
      if (step.source === "bases") {
        card = partCard({ id: item.id, name: item.name, description: item.tagline, iconName: item.emblem,
          color: item.color, meta: `$${item.price_usd}/mo`, pressed: state.base === item.id });
      } else if (step.source === "personalities") {
        card = partCard({ id: item.id, name: item.name, description: `${item.description}. "${item.sample}"`,
          iconName: "smile", color: base && base.color, pressed: state.personality === item.id });
      } else if (step.source === "skills") {
        const on = state.skills.includes(item.id);
        const suggested = base && base.suggested_skills.includes(item.id);
        card = partCard({ id: item.id, name: item.name, description: item.description, iconName: item.icon,
          color: base && base.color, pressed: on, meta: suggested ? "Suggested" : "", metaClass: "tag-suggested" });
      } else if (step.source === "guardrails") {
        card = partCard({ id: item.id, name: item.name, description: item.description, iconName: "shield",
          color: "#1AAE7A", pressed: state.guardrails.includes(item.id), disabled: item.locked,
          meta: item.locked ? "Always on" : "" });
      } else {
        card = partCard({ id: item.id, name: item.name, description: item.description, iconName: item.icon,
          color: base && base.color, pressed: state.integrations.includes(item.id),
          meta: `+$${CAT.pricing.integration_usd}/mo · Preview`, metaClass: "tag-preview" });
      }
      card.addEventListener("click", () => choose(step.source, item));
      box.append(card);
    });
  } else if (step.kind === "knowledge") {
    renderKnowledge();
  } else if (step.kind === "box") {
    const r = readiness();
    const note = document.createElement("div");
    note.className = "box-ready";
    const missing = Object.entries(r.steps).filter(([, ok]) => !ok).map(([k]) => k);
    note.textContent = missing.length
      ? `Almost there. Still missing: ${missing.join(", ")}. You can box it anyway and finish later.`
      : "Everything's snapped on. Your agent is ready to box!";
    box.append(note);
  }
}

function renderKnowledge() {
  const types = $("knowledge-types");
  types.replaceChildren(...CAT.knowledge_types.map((t) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "chip" + (t.id === selectedKnowledgeType ? " on" : "");
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", t.id === selectedKnowledgeType ? "true" : "false");
    b.textContent = t.name;
    b.title = t.description;
    b.addEventListener("click", () => {
      selectedKnowledgeType = t.id;
      $("k-text").placeholder = t.placeholder;
      renderKnowledge();
    });
    return b;
  }));
  $("k-text").placeholder = find("knowledge_types", selectedKnowledgeType).placeholder;
  const list = $("knowledge-list");
  list.replaceChildren(...state.knowledge.map((k, i) => {
    const li = document.createElement("li");
    const kind = document.createElement("span");
    kind.className = "chip small on";
    kind.textContent = find("knowledge_types", k.type).name;
    const label = document.createElement("span");
    label.className = "k-label";
    label.textContent = k.label || k.text.slice(0, 40);
    const rm = document.createElement("button");
    rm.type = "button";
    rm.className = "icon-btn";
    rm.setAttribute("aria-label", `Remove ${label.textContent}`);
    rm.innerHTML = window.icon("x", 16);
    rm.addEventListener("click", () => {
      const knowledge = state.knowledge.filter((_, j) => j !== i);
      set({ knowledge }, "Took it out of the backpack");
    });
    li.append(kind, label, rm);
    return li;
  }));
  if (!state.knowledge.length) {
    const li = document.createElement("li");
    li.className = "muted small empty";
    li.textContent = "The backpack is empty. Add a few things your customers ask about.";
    list.append(li);
  }
}

function renderSpec() {
  const nameInput = $("agent-name");
  if (document.activeElement !== nameInput) nameInput.value = state.name;
  const r = readiness();
  const circ = 2 * Math.PI * 18;
  $("ring-fg").style.strokeDasharray = `${(circ * r.percent) / 100} ${circ}`;
  $("ready-pct").textContent = `${r.percent}%`;
  const next = STEPS.find((s) => r.steps[s.id] === false);
  $("ready-text").textContent = next ? `Next: ${next.title.toLowerCase()}` : "Ready to box!";
  const base = find("bases", state.base);
  $("bench-hint").textContent = base ? `${base.name} · ${base.tagline}` : "Pick a base to start building";

  const q = quote();
  const ul = $("price-lines");
  ul.replaceChildren(...q.lines.map(([label, usd]) => {
    const li = document.createElement("li");
    const a = document.createElement("span");
    a.textContent = label;
    const b = document.createElement("span");
    b.textContent = `$${usd}`;
    li.append(a, b);
    return li;
  }));
  countTo(q.total);
}

function countTo(target) {
  const el = $("price-total");
  if (REDUCED || shownTotal === target) {
    shownTotal = target;
    el.textContent = `$${target}`;
    return;
  }
  const from = shownTotal;
  const start = performance.now();
  const step = (now) => {
    const t = Math.min(1, (now - start) / 350);
    el.textContent = `$${Math.round(from + (target - from) * (1 - Math.pow(1 - t, 3)))}`;
    if (t < 1) requestAnimationFrame(step);
  };
  shownTotal = target;
  el.classList.remove("bump");
  void el.offsetWidth;
  el.classList.add("bump");
  requestAnimationFrame(step);
}

// ------------------------------------------------------------------ actions
function choose(source, item) {
  if (source === "bases") {
    if (state.base === item.id) return;
    const starter = state.skills.length ? [] : item.suggested_skills;
    set({ base: item.id, skills: state.skills.length ? state.skills : [...starter] },
      starter.length ? `Snapped on: ${item.name} + ${starter.length} starter skills` : `Swapped base: ${item.name}`);
  } else if (source === "personalities") {
    set({ personality: item.id }, `New face: ${item.name}`);
  } else if (source === "skills") {
    const on = state.skills.includes(item.id);
    if (!on && state.skills.length >= CAT.pricing.max_skills) {
      toast(`That's a full set: ${CAT.pricing.max_skills} skills max.`);
      return;
    }
    set({ skills: on ? state.skills.filter((s) => s !== item.id) : [...state.skills, item.id] },
      on ? `Removed: ${item.name}` : `Snapped on: ${item.name}`);
  } else if (source === "guardrails") {
    if (item.locked) { toast("That one's always on. It keeps your customers safe."); return; }
    const on = state.guardrails.includes(item.id);
    set({ guardrails: on ? state.guardrails.filter((g) => g !== item.id) : [...state.guardrails, item.id] },
      on ? `Guardrail off: ${item.name}` : `Guardrail on: ${item.name}`);
  } else {
    const on = state.integrations.includes(item.id);
    set({ integrations: on ? state.integrations.filter((i) => i !== item.id) : [...state.integrations, item.id] },
      on ? `Unplugged: ${item.name}` : `Plugged in: ${item.name}`);
  }
}

function goTo(i) {
  if (STEPS[i].kind === "box") { set({ step: i }); openBox(); return; }
  set({ step: Math.min(Math.max(i, 0), STEPS.length - 1) });
}

function randomName() {
  const adj = NAME_PARTS.adj[Math.floor(Math.random() * NAME_PARTS.adj.length)];
  const noun = NAME_PARTS.noun[state.base] || "Bot";
  set({ name: `${adj} ${noun}` }, `Say hi to ${adj} ${noun}!`);
}

// ------------------------------------------------------------------ AI plumbing
let aiAvailable = false;
const buildPayload = () => ({
  name: state.name, base: state.base, personality: state.personality, skills: state.skills,
  knowledge: state.knowledge, guardrails: state.guardrails, integrations: state.integrations,
});

async function postJSON(path, body) {
  const resp = await fetch(path, {
    method: "POST", headers: { "content-type": "application/json", "x-agentshelf": "1" }, body: JSON.stringify(body),
  });
  let data = {};
  try { data = await resp.json(); } catch (_) { /* empty */ }
  if (!resp.ok) {
    const detail = data.error || (typeof data.detail === "string" ? data.detail : "Something went wrong.");
    throw Object.assign(new Error(detail), { fallback: !!data.fallback, status: resp.status });
  }
  return data;
}

async function checkAI() {
  try { aiAvailable = !!(await (await fetch("/api/ai")).json()).available; } catch (_) { aiAvailable = false; }
  $("ai-pill").textContent = aiAvailable ? "Live AI" : "Simulated";
  $("ai-pill").classList.toggle("live", aiAvailable);
  $("tech-open").classList.toggle("offline", !aiAvailable);
}

function bubble(who, text, extraClass = "") {
  const div = document.createElement("div");
  div.className = `bubble ${who} ${extraClass}`.trim();
  div.textContent = text;
  return div;
}

function typing() {
  const div = document.createElement("div");
  div.className = "bubble agent typing";
  div.setAttribute("aria-label", "typing");
  div.innerHTML = "<i></i><i></i><i></i>";
  return div;
}

// ------------------------------------------------------------------ the Tech
const TECH_HELLO = "Hey, I'm the Tech. Tell me about your business: what do you do, and what do customers ask you about most? I'll spec out an agent that fits.";
const TECH_STARTERS = ["I run a hair salon", "I sell products online", "I tutor students", "What's a guardrail?"];
let techItems = [];   // { who: "you" | "tech", text, suggestion?, local? }
let techBusy = false;

function openTech() {
  $("tech").hidden = false;
  $("tech-open").setAttribute("aria-expanded", "true");
  document.body.classList.add("tech-open");
  if (!techItems.length) techItems.push({ who: "tech", text: TECH_HELLO, local: true });
  renderTech();
  $("tech-input").focus();
}

function closeTech() {
  $("tech").hidden = true;
  $("tech-open").setAttribute("aria-expanded", "false");
  document.body.classList.remove("tech-open");
}

function workOrder(sg) {
  const card = document.createElement("div");
  card.className = "work-order";
  const head = document.createElement("div");
  head.className = "wo-head";
  head.innerHTML = `${window.icon("lines", 16)}<b>Work order</b>`;
  const why = document.createElement("p");
  why.className = "wo-why";
  why.textContent = sg.why;
  const list = document.createElement("dl");
  const row = (label, values) => {
    if (!values.length) return;
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.textContent = values.join(", ");
    list.append(dt, dd);
  };
  const names = (key, ids) => ids.map((id) => (find(key, id) || {}).name).filter(Boolean);
  row("Base", names("bases", [sg.base]));
  row("Personality", names("personalities", sg.personality ? [sg.personality] : []));
  row("Skills", names("skills", sg.skills));
  row("Guardrails", names("guardrails", sg.guardrails));
  row("Integrations", names("integrations", sg.integrations));
  if (sg.name) row("Name", [sg.name]);
  const apply = document.createElement("button");
  apply.type = "button";
  apply.className = "btn small";
  apply.textContent = "Try this setup";
  apply.addEventListener("click", () => applySuggestion(sg));
  card.append(head, why, list, apply);
  return card;
}

function applySuggestion(sg) {
  set({
    base: sg.base, personality: sg.personality || state.personality, skills: sg.skills,
    guardrails: sg.guardrails, integrations: sg.integrations, name: state.name || sg.name || "",
  }, "Work order applied. Take a look at your agent!");
  if (window.matchMedia("(max-width: 720px)").matches) closeTech();
}

function renderTech() {
  const log = $("tech-log");
  log.replaceChildren(...techItems.map((m) => {
    const wrap = document.createElement("div");
    wrap.className = `msg-row ${m.who}`;
    wrap.append(bubble(m.who === "you" ? "you" : "agent", m.text, m.error ? "note" : ""));
    if (m.suggestion) wrap.append(workOrder(m.suggestion));
    return wrap;
  }));
  if (techBusy) log.append(typing());
  log.scrollTop = log.scrollHeight;
  const starters = $("tech-starters");
  starters.hidden = techItems.some((m) => m.who === "you");
  starters.replaceChildren(...TECH_STARTERS.map((t) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "chip";
    b.textContent = t;
    b.addEventListener("click", () => sendTech(t));
    return b;
  }));
}

async function sendTech(text) {
  if (techBusy || !text) return;
  techItems.push({ who: "you", text });
  techBusy = true;
  renderTech();
  const messages = techItems.filter((m) => !m.local && !m.error)
    .map((m) => ({ role: m.who === "you" ? "user" : "assistant", content: m.text.slice(0, 1000) })).slice(-14);
  try {
    const out = await postJSON("/api/tech", { build: buildPayload(), messages });
    techItems.push({ who: "tech", text: out.reply, suggestion: out.suggestion });
  } catch (err) {
    techItems.push({ who: "tech", text: err.message, error: true });
    if (err.fallback) checkAI();
  } finally {
    techBusy = false;
    renderTech();
  }
}

// ------------------------------------------------------------------ the Demo Booth
let boothItems = [];  // { who: "you" | "agent", text, sim? }
let boothBusy = false;

function personaWrap(text) {
  const p = find("personalities", state.personality);
  if (!p) return text;
  if (p.id === "concise") {
    // Keep it short, but never drop a follow-up question (e.g. the human handoff offer).
    const parts = text.split(/(?<=[.!?])\s/);
    const question = parts.find((s, i) => i > 0 && s.endsWith("?"));
    return question ? `${parts[0]} ${question}` : parts[0];
  }
  return `${p.sample} ${text}`;
}

// Offline fallback: a rule-based stand-in that also reports which parts it used.
function simulateReply(msg) {
  const sig = { used_knowledge: [], skills_used: [], guardrails_triggered: [] };
  const base = find("bases", state.base);
  if (!base) return { reply: "Pick a base first so I know what my job is!", signals: sig };
  const text = msg.toLowerCase();
  const words = text.match(/[a-z]{4,}/g) || [];
  const hitIndex = state.knowledge.findIndex((k) => words.some((w) => (k.label + " " + k.text).toLowerCase().includes(w)));
  if (hitIndex >= 0) {
    sig.used_knowledge.push(hitIndex + 1);
    if (state.skills.includes("answer_faq")) sig.skills_used.push("answer_faq");
    return { reply: personaWrap(state.knowledge[hitIndex].text.replace(/\s+/g, " ").slice(0, 180)), signals: sig };
  }
  if (/\b(book|appointment|schedule|reschedul|meeting|tuesday|monday|friday)\w*/.test(text) && state.skills.includes("book_meetings")) {
    sig.skills_used.push("book_meetings");
    return { reply: personaWrap(`I can book that for you. What day works best?${state.integrations.includes("calendar") ? " I'll check the calendar." : ""}`), signals: sig };
  }
  if (/\b(price|cost|how much)\b/.test(text) && !state.knowledge.some((k) => k.type === "prices")) {
    return { reply: "I don't have your price list yet. Add one to my backpack and I'll answer this.", signals: sig };
  }
  if (/\b(doctor|lawyer|invest|diagnos|medical|legal)\w*/.test(text) && state.guardrails.includes("no_advice")) {
    sig.guardrails_triggered.push("no_advice");
    return { reply: "I can't give medical, legal, or financial advice, but I can point you to someone who can.", signals: sig };
  }
  const handoff = state.skills.includes("handoff") || state.guardrails.includes("handoff_when_unsure");
  if (/\b(real person|human|someone)\b/.test(text) && handoff) {
    if (state.skills.includes("handoff")) sig.skills_used.push("handoff");
    if (state.guardrails.includes("handoff_when_unsure") && !state.skills.includes("handoff")) sig.guardrails_triggered.push("handoff_when_unsure");
    return { reply: personaWrap("Of course, I'll connect you with someone on the team."), signals: sig };
  }
  if (state.guardrails.includes("on_topic")) {
    sig.guardrails_triggered.push("on_topic");
    if (state.guardrails.includes("handoff_when_unsure")) sig.guardrails_triggered.push("handoff_when_unsure");
    else if (state.skills.includes("handoff")) sig.skills_used.push("handoff");
    return { reply: personaWrap(`I'm not sure about that one.${handoff ? " Want me to connect you with someone on the team?" : " Could you ask me something about our business?"}`), signals: sig };
  }
  return { reply: personaWrap(base.greeting), signals: sig };
}

function pedalList() {
  const peds = [];
  state.knowledge.forEach((k, i) => peds.push({ key: `k:${i + 1}`, icon: "backpack", label: k.label || find("knowledge_types", k.type).name, kind: "knowledge" }));
  state.skills.forEach((id) => { const s = find("skills", id); if (s) peds.push({ key: `s:${id}`, icon: s.icon, label: s.name, kind: "skill" }); });
  state.guardrails.forEach((id) => { const g = find("guardrails", id); if (g) peds.push({ key: `g:${id}`, icon: "shield", label: g.name, kind: "guardrail" }); });
  return peds;
}

function renderPedals() {
  const board = $("pedals");
  const peds = pedalList();
  board.replaceChildren(...peds.map((p) => {
    const el = document.createElement("div");
    el.className = `pedal ${p.kind}`;
    el.dataset.key = p.key;
    el.innerHTML = `<span class="pedal-led" aria-hidden="true"></span><span class="pedal-icon">${window.icon(p.icon, 18)}</span><span class="pedal-label"></span><span class="pedal-switch" aria-hidden="true"></span>`;
    el.querySelector(".pedal-label").textContent = p.label;
    return el;
  }));
  if (!peds.length) {
    const empty = document.createElement("p");
    empty.className = "pedal-empty";
    empty.textContent = "No pedals yet. Snap on skills and pack some knowledge to fill the board.";
    board.append(empty);
  }
}

function lightPedals(signals) {
  const keys = [
    ...(signals.used_knowledge || []).map((n) => `k:${n}`),
    ...(signals.skills_used || []).map((id) => `s:${id}`),
    ...(signals.guardrails_triggered || []).map((id) => `g:${id}`),
  ];
  keys.forEach((key) => {
    const el = $("pedals").querySelector(`[data-key="${CSS.escape(key)}"]`);
    if (!el) return;
    el.classList.remove("lit");
    void el.offsetWidth;
    el.classList.add("lit");
    setTimeout(() => el.classList.remove("lit"), 2600);
  });
}

function renderBooth() {
  const base = find("bases", state.base);
  $("booth-title").textContent = state.name || (base ? `Your ${base.name}` : "Your agent");
  $("booth-pill").textContent = aiAvailable ? "Live AI" : "Simulated";
  $("booth-pill").classList.toggle("live", aiAvailable);
  const log = $("booth-log");
  const items = boothItems.length ? boothItems : [{ who: "agent", text: personaWrap(base ? base.greeting : "Hi!"), hello: true }];
  log.replaceChildren(...items.map((m) => {
    const row = document.createElement("div");
    row.className = `msg-row ${m.who}`;
    row.append(bubble(m.who, m.text, m.note ? "note" : ""));
    return row;
  }));
  if (boothBusy) log.append(typing());
  log.scrollTop = log.scrollHeight;
  $("booth-riffs").replaceChildren(...(base ? base.riffs : []).map((r) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "chip riff";
    b.innerHTML = `${window.icon("bubble", 14)}<span></span>`;
    b.querySelector("span").textContent = r;
    b.addEventListener("click", () => sendBooth(r));
    return b;
  }));
}

function openBooth() {
  if (!state.base) { toast("Pick a base first, then plug in."); goTo(0); return; }
  $("box-overlay").hidden = true;
  window.renderFigure($("booth-figure"), state, CAT, null, false);
  renderPedals();
  renderBooth();
  $("booth").hidden = false;
  document.body.classList.add("no-scroll");
  $("booth-input").focus();
}

function closeBooth() {
  $("booth").hidden = true;
  document.body.classList.remove("no-scroll");
}

async function sendBooth(text) {
  if (boothBusy || !text) return;
  boothItems.push({ who: "you", text });
  boothBusy = true;
  renderBooth();
  let out = null;
  if (aiAvailable) {
    const messages = boothItems.filter((m) => !m.note)
      .map((m) => ({ role: m.who === "you" ? "user" : "assistant", content: m.text.slice(0, 1000) })).slice(-12);
    try {
      out = await postJSON("/api/demo", { build: buildPayload(), messages });
    } catch (err) {
      if (err.fallback) { await checkAI(); boothItems.push({ who: "agent", text: "(AI went offline, switching to simulated replies.)", note: true }); }
      else { boothItems.push({ who: "agent", text: err.message, note: true }); }
    }
  }
  if (!out && !aiAvailable) {
    await new Promise((r) => setTimeout(r, REDUCED ? 0 : 450));
    out = simulateReply(text);
  }
  boothBusy = false;
  if (out) boothItems.push({ who: "agent", text: out.reply });
  boothItems = boothItems.slice(-30);
  renderBooth();
  if (out) lightPedals(out.signals || {});
}

// ------------------------------------------------------------------ the box
function openBox() {
  const base = find("bases", state.base);
  const p = find("personalities", state.personality);
  window.renderFigure($("box-figure"), state, CAT, null, false);
  $("box-name").textContent = state.name || (base ? `My ${base.name}` : "My Agent");
  $("box-sub").textContent = [base && base.tagline, p && `${p.name} personality`].filter(Boolean).join(" · ") || "Build in progress";
  const inc = [
    ...state.skills.map((id) => find("skills", id).name),
    state.knowledge.length && `${state.knowledge.length} knowledge source${state.knowledge.length > 1 ? "s" : ""}`,
    `${state.guardrails.length} guardrails`,
    ...state.integrations.map((id) => find("integrations", id).name),
  ].filter(Boolean);
  $("box-includes").replaceChildren(...inc.map((t) => {
    const li = document.createElement("li");
    li.textContent = t;
    return li;
  }));
  $("box-price").textContent = `$${quote().total}`;
  $("box-overlay").hidden = false;
  $("take-home-btn").focus();
}

function closeBox() {
  $("box-overlay").hidden = true;
  if (STEPS[state.step].kind === "box") set({ step: state.step - 1 });
}

function downloadBuild() {
  const data = { ...state };
  delete data.step;
  const blob = new Blob([JSON.stringify({ agentshelf: 1, build: data, monthly_usd: quote().total }, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${(state.name || "agent").replace(/[^a-z0-9]+/gi, "-").toLowerCase()}.agentshelf.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// ------------------------------------------------------------------ toast
let toastTimer = null;
function toast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 2200);
}

// ------------------------------------------------------------------ wiring
document.addEventListener("DOMContentLoaded", async () => {
  $("dice-btn").innerHTML = window.icon("dice", 18);
  try {
    CAT = await (await fetch("/api/catalog")).json();
  } catch (_) {
    $("bin-title").textContent = "Couldn't load the parts bin. Refresh to try again.";
    return;
  }
  state = load();
  if (STEPS[state.step].kind === "box") state.step -= 1;
  render();

  $("back-btn").addEventListener("click", () => goTo(state.step - 1));
  $("next-btn").addEventListener("click", () => goTo(state.step + 1));
  $("agent-name").addEventListener("input", (e) => { state.name = e.target.value.slice(0, 40); save(); figureKeys = window.renderFigure($("figure"), state, CAT, figureKeys, false); });
  $("dice-btn").addEventListener("click", randomName);
  $("reset-btn").addEventListener("click", () => {
    if (!window.confirm("Start over with a blank agent?")) return;
    techItems = [];
    boothItems = [];
    figureKeys = null;
    state = freshState();
    save();
    render();
    toast("Fresh workbench!");
  });

  $("knowledge-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const text = $("k-text").value.trim();
    if (!text) { toast("Add something for it to know first."); return; }
    if (state.knowledge.length >= CAT.pricing.max_knowledge) { toast("The backpack is full."); return; }
    const label = $("k-label").value.trim();
    set({ knowledge: [...state.knowledge, { type: selectedKnowledgeType, label, text }] }, "Packed into the backpack");
    $("k-label").value = "";
    $("k-text").value = "";
  });

  $("tech-open").addEventListener("click", () => ($("tech").hidden ? openTech() : closeTech()));
  $("tech-close").innerHTML = window.icon("x", 16);
  $("tech-close").addEventListener("click", closeTech);
  $("tech-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const text = $("tech-input").value.trim();
    $("tech-input").value = "";
    sendTech(text);
  });
  $("booth-open").addEventListener("click", openBooth);
  $("box-try-btn").addEventListener("click", openBooth);
  $("booth-close").addEventListener("click", closeBooth);
  $("booth-box").addEventListener("click", () => { closeBooth(); goTo(STEPS.length - 1); });
  $("booth-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const text = $("booth-input").value.trim();
    $("booth-input").value = "";
    sendBooth(text);
  });
  checkAI();

  $("take-home-btn").addEventListener("click", () => toast("Checkout is coming soon! Your build is saved in this browser."));
  $("download-btn").addEventListener("click", downloadBuild);
  $("close-box-btn").addEventListener("click", closeBox);
  $("box-overlay").addEventListener("click", (e) => { if (e.target.id === "box-overlay") closeBox(); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("booth").hidden) closeBooth();
    else if (!$("box-overlay").hidden) closeBox();
    else if (!$("tech").hidden) closeTech();
  });
});
