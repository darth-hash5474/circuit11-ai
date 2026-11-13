// Circuit11 AI workshop: one state object, re-rendered on every change.
// All user text goes in via textContent (or escaped in figure.js), never as raw HTML.
"use strict";

const $ = (id) => document.getElementById(id);
const REDUCED = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const STEPS = [
  { id: "base", label: "Job", title: "Choose its job", help: "What should your AI assistant do? You can change this any time.", kind: "single", source: "bases" },
  { id: "personality", label: "Personality", title: "Give it a personality", help: "How should it sound when it talks to your customers?", kind: "single", source: "personalities" },
  { id: "skills", label: "Skills", title: "Choose its skills", help: "Pick up to 6 things it can do, like bookings, orders, or answering questions and passing the tricky ones to you. The first 3 are included in the price.", kind: "multi", source: "skills" },
  { id: "knowledge", label: "Info", title: "Teach it about your business", help: "Add the info it needs, like your hours, prices, and policies.", kind: "knowledge" },
  { id: "guardrails", label: "Rules", title: "Set its rules", help: "Rules it always follows. The first two are always on to keep you and your customers safe.", kind: "multi", source: "guardrails" },
  { id: "box", label: "Review", title: "Review and finish", help: "Look over your AI assistant and get started.", kind: "box" },
];

// One-word names, like a real assistant would have (not "Sunny Helper"). Avoids other companies' AI names.
const NAME_IDEAS = [
  "Ada", "Juno", "Milo", "Nova", "Remy", "Iris", "Ollie", "Wren", "Theo", "Mabel",
  "Quinn", "Hazel", "Arlo", "Ivy", "Felix", "Pearl", "Rory", "June", "Otis", "Luna",
  "Sage", "Finn", "Maple", "Echo", "Rosie", "Atlas", "Penny", "Kit", "Lark", "Bea",
];

let CAT = null;
let state = null;
let figureKeys = null;
let shownTotal = 0;
let selectedKnowledgeType = "faq";
let currentUser = null;
let assistantId = null;
let shelfFilter = "all";
let shelfItems = [];
let authMode = "login";
let saveTimer = null;
let saveInFlight = null;
let saveDirty = false;
let saveRevision = 0;
let openBoothAfterLoad = false;
let boothFromShelf = false;
let routeVersion = 0;
let openStepAfterLoad = null;  // e.g. 3 = the Info step, after copying a demo

// "Build one like this" from the Demo Lab survives a trip through login/signup.
const PENDING_DEMO = "deskflyai_pending_demo";
function rememberDemo(id) { try { sessionStorage.setItem(PENDING_DEMO, id); } catch (_) {} }
function takeDemo() {
  try { const id = sessionStorage.getItem(PENDING_DEMO); sessionStorage.removeItem(PENDING_DEMO); return id; }
  catch (_) { return null; }
}

async function startFromDemo(scenario) {
  const item = await apiJSON("/api/assistants/from-demo", { method: "POST", body: { scenario } });
  openStepAfterLoad = STEPS.findIndex((s) => s.id === "knowledge");
  window.location.replace(`#/build/${encodeURIComponent(item.id)}`);  // Back won't make a second copy
  const hints = (item.info_hints || []).join(", ");
  toast(`Copied the setup from ${item.from_demo}. Now add your own info` + (hints ? `, like: ${hints}.` : "."), 7000);
}
let verificationAssistantId = null;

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
  out.skills = okList(Array.isArray(s.skills) ? s.skills.map((id) => (CAT.legacy_skills || {})[id] || id) : s.skills, "skills").slice(0, CAT.pricing.max_skills);
  out.integrations = okList(s.integrations, "integrations");
  out.guardrails = [...new Set([...CAT.guardrails.filter((g) => g.locked).map((g) => g.id), ...okList(s.guardrails, "guardrails")])];
  out.knowledge = Array.isArray(s.knowledge)
    ? s.knowledge.filter((k) => k && ids("knowledge_types").has(k.type)).slice(0, CAT.pricing.max_knowledge)
      .map((k) => ({ type: k.type, label: String(k.label || "").slice(0, 60), text: String(k.text || "").slice(0, 4000) }))
    : [];
  return out;
}

function set(patch, message) {
  state = { ...state, ...patch };
  render();
  queueSave();
  if (message) toast(message);
}

function showView(view) {
  $("auth-view").hidden = view !== "auth";
  $("shelf-view").hidden = view !== "shelf";
  $("workshop-view").hidden = view !== "workshop";
  $("start-view").hidden = view !== "start";
  $("edit-view").hidden = view !== "edit";
  $("to-shelf").hidden = view !== "workshop";
  $("save-state").hidden = view !== "workshop";
  $("tech-open").hidden = view !== "workshop";
  if (view !== "workshop" && view !== "edit") {   // leaving the workshop closes the review card and test drive, so they don't cover the next page
    $("box-overlay").hidden = true;
    $("booth").hidden = true;
    document.body.classList.remove("no-scroll");
  }
  $("account").hidden = !currentUser || view === "auth";
  $("account-email").textContent = currentUser ? currentUser.email : "";
}

function showAuthError(message = "") {
  $("auth-error").textContent = message;
}

// Modes: login, signup, forgot (email me a link), reset (choose a new password from the link).
let resetToken = null;
function setAuthMode(mode) {
  authMode = mode;
  const signup = mode === "signup";
  const tabbed = mode === "login" || mode === "signup";
  $("tab-login").setAttribute("aria-selected", mode === "login" ? "true" : "false");
  $("tab-signup").setAttribute("aria-selected", signup ? "true" : "false");
  document.querySelector(".auth-tabs").hidden = !tabbed;
  $("auth-email-row").hidden = mode === "reset";
  $("auth-password-row").hidden = mode === "forgot";
  $("auth-password-label").textContent = mode === "reset" ? "New password" : "Password";
  $("auth-submit").textContent = { login: "Log in", signup: "Create account",
    forgot: "Email me a reset link", reset: "Save new password" }[mode];
  $("auth-password").autocomplete = signup || mode === "reset" ? "new-password" : "current-password";
  $("auth-hint").hidden = !(signup || mode === "reset");
  $("auth-lead").hidden = tabbed;
  $("auth-lead").textContent = mode === "forgot" ? "Enter your email and we'll send you a link to choose a new password."
    : mode === "reset" ? "Choose a new password. You'll be logged in, and logged out everywhere else." : "";
  $("auth-forgot").hidden = mode !== "login";
  $("auth-back").hidden = tabbed;
  $("auth-ok").textContent = "";
  showAuthError();
}

async function apiJSON(path, options = {}) {
  const method = options.method || "GET";
  const headers = {};
  if (options.body !== undefined) {
    headers["content-type"] = "application/json";
    headers["x-deskflyai"] = "1";
  }
  const response = await fetch(path, {
    method, headers, body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });
  let data = {};
  try { data = await response.json(); } catch (_) { /* empty response */ }
  if (response.status === 401 && !path.startsWith("/api/auth/") && path !== "/api/me") {
    currentUser = null;
    window.location.hash = "#/login";
  }
  if (!response.ok) {
    const detail = data.error || (typeof data.detail === "string" ? data.detail : "Something went wrong.");
    throw Object.assign(new Error(detail), { fallback: !!data.fallback, status: response.status });
  }
  return data;
}

function queueSave() {
  if (!assistantId || !$("workshop-view") || $("workshop-view").hidden) return;
  saveDirty = true;
  saveRevision += 1;
  $("save-state").textContent = "Saving…";
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveNow, 600);
}

async function saveNow() {
  clearTimeout(saveTimer);
  if (!assistantId || !saveDirty) return;
  if (saveInFlight) {
    await saveInFlight;
    if (saveDirty) await saveNow();
    return;
  }
  const id = assistantId;
  const revision = saveRevision;
  const payload = buildPayload();
  $("save-state").textContent = "Saving…";
  saveInFlight = apiJSON(`/api/assistants/${encodeURIComponent(id)}`, {
    method: "PUT", body: { build: payload },
  }).then(() => {
    if (assistantId === id) {
      if (saveRevision === revision) saveDirty = false;
      $("save-state").textContent = saveDirty ? "Saving…" : "Saved";
    }
  }).catch((err) => {
    if (assistantId === id) {
      if (saveRevision === revision) saveDirty = false;
      $("save-state").textContent = "Couldn't save";
    }
    toast(err.message);
  }).finally(() => {
    saveInFlight = null;
  });
  await saveInFlight;
  if (saveDirty && assistantId === id) await saveNow();
}

async function route() {
  const version = ++routeVersion;
  if (assistantId) await saveNow();
  if (version !== routeVersion) return;
  const path = window.location.hash.replace(/^#\/?/, "");
  const parts = path.split("/").filter(Boolean);
  try {
    if (parts[0] === "golive" && parts[1] && parts[2]) {   // the one-click link in the go-live email
      try { sessionStorage.setItem("deskflyai_golive", JSON.stringify({ id: parts[1], code: parts[2] })); } catch (e) { /* fine */ }
      history.replaceState(null, "", currentUser ? "#/shelf" : "#/login");
      return route();
    }
    if (parts[0] === "verify" && parts[1]) {   // the link in the confirmation email
      const token = parts[1];
      history.replaceState(null, "", currentUser ? "#/shelf" : "#/login");   // keep the one-time link out of history
      try {
        await apiJSON("/api/auth/verify", { method: "POST", body: { token } });
        toast("Your email is confirmed. Thank you!", 4000);
      } catch (err) {
        toast(err.message, 6000);
      }
      return route();
    }
    if (parts[0] === "reset" && parts[1]) {
      resetToken = parts[1];
      history.replaceState(null, "", "#/reset");   // keep the one-time link out of history
      setAuthMode("reset");
      showView("auth");
      return;
    }
    if (parts[0] === "reset" && resetToken) { showView("auth"); return; }
    if (!currentUser) {
      if (parts[0] === "signup") {   // "Build yours free" on the homepage
        setAuthMode("signup");
        showView("auth");
        return;
      }
      if (parts[0] === "new" && parts[1]) {
        rememberDemo(parts[1]);
        setAuthMode("signup");
        toast("Create a free account (or log in) and we'll set up your copy.", 5000);
      }
      if (parts[0] !== "login") window.location.hash = "#/login";
      showView("auth");
      return;
    }
    if (parts[0] === "start") {
      assistantId = null;
      state = null;
      showView("start");
      $("st-business").focus();
      return;
    }
    if (parts[0] === "new" && parts[1]) {
      takeDemo();
      await startFromDemo(parts[1]);
      return;
    }
    if (parts[0] === "build" && parts[1]) {
      const item = await apiJSON(`/api/assistants/${encodeURIComponent(parts[1])}`);
      if (version !== routeVersion) return;
      assistantId = item.id;
      state = sanitize(item.build);
      state.step = 0;
      if (openStepAfterLoad != null && openStepAfterLoad >= 0) state.step = openStepAfterLoad;
      openStepAfterLoad = null;
      figureKeys = null;
      showView("edit");
      renderEdit();
      checkAI();
      if (openBoothAfterLoad) {
        openBoothAfterLoad = false;
        boothFromShelf = true;
        openBooth();
      }
      return;
    }
    assistantId = null;
    state = null;
    if (parts[0] === "login") {
      window.location.hash = "#/shelf";
      return;
    }
    showView("shelf");
    await loadShelf();
    try {
      const pending = JSON.parse(sessionStorage.getItem("deskflyai_golive") || "null");
      if (pending && pending.id) openLaunch(pending.id, "");   // launch.js picks the code up and fills it in
    } catch (e) { /* fine */ }
    if (window.location.hash.includes("checkout=success")) {
      verificationAssistantId = null;
      renderShelf();
      toast("Subscription active. Your assistant can now answer up to 2,000 customer messages a month.");
    }
  } catch (err) {
    if (version !== routeVersion) return;
    if (err.status === 401) return;
    toast(err.message);
    if (parts[0] === "build" || parts[0] === "new") {
      window.location.hash = "#/shelf";
    } else {
      showView("shelf");
      $("shelf-list").textContent = "Couldn't load your shelf. Please try again.";
    }
  }
}

// ------------------------------------------------------------------ derived
const find = (key, id) => CAT[key].find((x) => x.id === id);

function quote(buildState = state) {
  const p = CAT.pricing;
  const lines = [];
  const base = find("bases", buildState.base);
  if (base) lines.push([`${base.name}`, base.price_usd]);
  const xs = Math.max(0, buildState.skills.length - p.included_skills);
  if (xs) lines.push([`${xs} extra skill${xs > 1 ? "s" : ""}`, xs * p.extra_skill_usd]);
  const xk = Math.max(0, buildState.knowledge.length - p.included_knowledge);
  if (xk) lines.push([`${xk} extra piece${xk > 1 ? "s" : ""} of info`, xk * p.extra_knowledge_usd]);
  return { lines, total: lines.reduce((sum, [, usd]) => sum + usd, 0) };
}

function readiness(buildState = state) {
  const locked = CAT.guardrails.filter((g) => g.locked).map((g) => g.id);
  const steps = {
    base: !!buildState.base, personality: !!buildState.personality, skills: buildState.skills.length > 0,
    knowledge: buildState.knowledge.length > 0, guardrails: locked.every((g) => buildState.guardrails.includes(g)),
  };
  const done = Object.values(steps).filter(Boolean).length;
  return { steps, percent: Math.round((100 * done) / Object.keys(steps).length) };
}

async function loadShelf() {
  const data = await apiJSON("/api/assistants");
  shelfItems = data.assistants;
  renderShelf();
  refreshVerifyBanner();
}

// Ask whether this account still has to confirm its email, and show the banner if so.
async function refreshVerifyBanner() {
  const banner = $("verify-banner");
  banner.hidden = true;
  if (!currentUser) return;
  try {
    const status = await apiJSON("/api/auth/verify");
    if (status.enabled && !status.verified) {
      $("verify-text").textContent = `Please confirm ${status.email}. We emailed you a link when you signed up.`;
      banner.hidden = false;
    }
  } catch (_) { /* the banner is a convenience: never let it get in the way of the shelf */ }
}

function renderShelf() {
  const counts = {
    all: shelfItems.length,
    active: shelfItems.filter((item) => item.active).length,
    inactive: shelfItems.filter((item) => !item.active).length,
  };
  const filters = $("shelf-filters");
  filters.replaceChildren(...[
    ["all", "All"], ["active", "Active"], ["inactive", "Inactive"],
  ].map(([key, label]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "shelf-filter";
    button.setAttribute("role", "tab");
    button.setAttribute("aria-selected", shelfFilter === key ? "true" : "false");
    button.textContent = `${label} (${counts[key]})`;
    button.addEventListener("click", () => { shelfFilter = key; renderShelf(); });
    return button;
  }));
  const visible = shelfItems.filter((item) => shelfFilter === "all" ||
    (shelfFilter === "active" ? item.active : !item.active));
  const list = $("shelf-list");
  if (!visible.length) {
    const empty = document.createElement("div");
    empty.className = "shelf-empty panel";
    const title = document.createElement("h2");
    title.textContent = shelfItems.length ? "No assistants here" : "No receptionist yet";
    const copy = document.createElement("p");
    copy.className = "muted";
    copy.textContent = shelfItems.length ? "Try another filter, or add a new assistant." :
      "Answer a few questions about your company and we will build it. You can test it before it goes on your website.";
    const add = document.createElement("button");
    add.type = "button";
    add.className = "btn";
    add.textContent = "Set up a receptionist";
    add.addEventListener("click", addAssistant);
    empty.append(title, copy, add);
    list.replaceChildren(empty);
    return;
  }
  list.replaceChildren(...visible.map((item) => {
    const build = sanitize(item.build);
    const base = find("bases", build.base);
    const price = quote(build).total;
    const ready = readiness(build).percent;
    const row = document.createElement("article");
    row.className = `assistant-row${item.active ? " active" : " inactive"}`;

    const thumb = document.createElement("div");
    thumb.className = "assistant-thumb";
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 260 340");
    svg.setAttribute("aria-hidden", "true");
    window.renderFigure(svg, build, CAT, null, false);
    thumb.append(svg);

    const details = document.createElement("div");
    details.className = "assistant-details";
    const title = document.createElement("h2");
    title.textContent = build.name || (base ? `My ${base.name}` : "Untitled assistant");
    const summary = document.createElement("p");
    summary.className = "assistant-summary";
    summary.textContent = base ? `${base.name} · ${base.tagline}` : "Choose a job to finish setting it up";
    const actions = document.createElement("div");
    actions.className = "assistant-actions";
    const goLive = async () => {
      const result = await apiJSON(`/api/assistants/${encodeURIComponent(item.id)}/go-live`, {
        method: "POST", body: {},
      });
      verificationAssistantId = item.id;
      renderShelf();
      toast(`A verification code was sent to ${currentUser.email}`);
      $("go-live-code").focus();
    };
    const manageBilling = async () => {
      const result = await apiJSON(`/api/assistants/${encodeURIComponent(item.id)}/billing-portal`, {
        method: "POST", body: {},
      });
      window.location.assign(result.url);
    };
    const actionsList = [
      ["Customize", () => { window.location.hash = `#/build/${encodeURIComponent(item.id)}`; }],
      ["Test drive", () => {
        openBoothAfterLoad = true;
        window.location.hash = `#/build/${encodeURIComponent(item.id)}`;
        if (window.location.hash === `#/build/${encodeURIComponent(item.id)}`) route();
      }],
      [item.website ? "Website settings" : "Put on my website", () => openLaunch(item.id, title.textContent)],
      ["Duplicate", async () => {
        await apiJSON(`/api/assistants/${encodeURIComponent(item.id)}/duplicate`, { method: "POST", body: {} });
        await loadShelf();
        toast("Assistant duplicated");
      }],
    ];
    const portalAvailable = ["active", "past_due", "unpaid", "incomplete", "canceled"].includes(item.billing_status);
    if (item.billing_status !== "active" && !["past_due", "unpaid", "incomplete"].includes(item.billing_status)) {
      actionsList.push([item.billing_status === "checkout_pending" ? "Continue checkout" : "Upgrade", goLive]);
    }
    if (portalAvailable) actionsList.push(["Billing", () => openBilling(item.id, title.textContent, manageBilling)]);
    if (!["active", "past_due", "unpaid", "incomplete", "checkout_pending"].includes(item.billing_status)) {
      actionsList.push(["Delete", async () => {
        if (!window.confirm(`Delete ${title.textContent}? This can't be undone.`)) return;
        await apiJSON(`/api/assistants/${encodeURIComponent(item.id)}`, { method: "DELETE", body: {} });
        if (verificationAssistantId === item.id) verificationAssistantId = null;
        await loadShelf();
        toast("Assistant deleted");
      }]);
    }
    actionsList.forEach(([label, action]) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = label === "Upgrade" || label === "Continue checkout" ? "btn upgrade-btn" : "text-action";
      button.textContent = label;
      button.addEventListener("click", async () => {
        try { await action(); } catch (err) { toast(err.message); }
      });
      actions.append(button);
    });
    details.append(title, summary, actions);
    const use = item.website && item.website.usage;
    if (use && use.used >= 0.8 * use.limit) {
      const nudge = document.createElement("p");
      const out = use.used >= use.limit;
      nudge.className = `usage-nudge${out ? " out" : ""}`;
      const free = use.limit <= 50;
      nudge.textContent = out
        ? `Out of customer messages this month (${use.used} of ${use.limit}). Customers are asked to contact you directly` +
          (free ? ". Upgrade for 2,000 a month." : " until next month.")
        : `Almost out of customer messages (${use.used} of ${use.limit} this month).` +
          (free ? " Upgrade for 2,000 a month." : "");
      details.append(nudge);
    }
    if (verificationAssistantId === item.id) {
      const form = document.createElement("form");
      form.className = "go-live-form";
      const label = document.createElement("label");
      label.className = "label";
      label.htmlFor = "go-live-code";
      label.textContent = "Email verification code";
      const code = document.createElement("input");
      code.id = "go-live-code";
      code.type = "text";
      code.autocomplete = "one-time-code";
      code.maxLength = 100;
      code.required = true;
      code.placeholder = "Paste the code from your email";
      const submit = document.createElement("button");
      submit.type = "submit";
      submit.className = "btn small";
      submit.textContent = "Verify and continue";
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "text-action";
      cancel.textContent = "Cancel";
      cancel.addEventListener("click", () => {
        verificationAssistantId = null;
        renderShelf();
      });
      const term = document.createElement("select");
      term.setAttribute("aria-label", "Plan length");
      [["monthly", "Monthly"], ["quarterly", "3 months, save 5%"], ["semiannual", "6 months, save 10%"],
       ["yearly", "12 months, save 17%"]].forEach(([value, text]) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = text;
        term.append(option);
      });
      form.append(label, code, term, submit, cancel);
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        submit.disabled = true;
        try {
          const result = await apiJSON(`/api/assistants/${encodeURIComponent(item.id)}/go-live/verify`, {
            method: "POST", body: { code: code.value, term: term.value },
          });
          window.location.assign(result.checkout_url);
        } catch (err) {
          toast(err.message);
          submit.disabled = false;
        }
      });
      details.append(form);
    }

    const meta = document.createElement("div");
    meta.className = "assistant-meta";
    const status = document.createElement("span");
    status.className = `billing-status ${item.active ? "live" : ""}`;
    const statusLabels = {
      active: "Subscription active", checkout_pending: "Checkout pending", past_due: "Payment past due",
      unpaid: "Payment failed", incomplete: "Payment pending", canceled: "Subscription canceled",
    };
    status.textContent = statusLabels[item.billing_status] || "Not subscribed";
    const progress = document.createElement("span");
    progress.className = "assistant-stat";
    progress.textContent = `${ready}% ready`;
    const monthly = document.createElement("span");
    monthly.className = "assistant-stat price-stat";
    const amount = item.active && item.billing_amount_cents != null ? item.billing_amount_cents / 100 : price;
    monthly.textContent = `$${amount}/mo`;
    const edited = document.createElement("span");
    edited.className = "assistant-edited";
    edited.textContent = `Edited ${new Intl.DateTimeFormat(undefined, { dateStyle: "medium" })
      .format(new Date(item.updated_at * 1000))}`;
    const site = document.createElement("span");
    site.className = `website-status ${item.website ? item.website.status : "off"}`;
    site.textContent = !item.website ? "Not on a website" :
      (item.website.status === "live" ? "On your website" : "Paused on website");
    meta.append(site, status, progress, monthly, edited);
    row.append(thumb, details, meta);
    return row;
  }));
}

async function addSample() {
  try {
    const item = await apiJSON("/api/assistants/sample", { method: "POST", body: {} });
    toast("Added the sample plumbing receptionist.");
    await loadShelf();
    return item;
  } catch (err) { toast(err.message); }
}

const DEFAULT_INFO = [["faq", "Services and towns"], ["faq", "Hours and reply time"], ["policy", "Emergencies and pricing"]];

function renderEdit() {
  $("ed-name").value = state.name;
  $("ed-error").textContent = "";
  $("ed-status").textContent = "";
  if (!state.knowledge.length) state.knowledge = DEFAULT_INFO.map(([type, label]) => ({ type, label, text: "" }));
  $("ed-info").replaceChildren(...state.knowledge.map((item, i) => {
    const wrap = document.createElement("div");
    const label = document.createElement("label");
    label.className = "label";
    label.htmlFor = `ed-k${i}`;
    label.textContent = item.label || "Info";
    const box = document.createElement("textarea");
    box.id = `ed-k${i}`;
    box.rows = 5;
    box.maxLength = 4000;
    box.value = item.text;
    box.addEventListener("input", () => { state.knowledge[i].text = box.value; $("ed-status").textContent = "Unsaved changes"; });
    wrap.append(label, box);
    return wrap;
  }));
}

async function saveEdit() {
  state.name = $("ed-name").value.trim().slice(0, 40);
  const payload = buildPayload();
  payload.knowledge = payload.knowledge.filter((k) => k.text.trim());
  if (!payload.name || !payload.knowledge.length) { $("ed-error").textContent = "Add a company name and some info first."; return false; }
  $("ed-error").textContent = "";
  try {
    await apiJSON(`/api/assistants/${encodeURIComponent(assistantId)}`, { method: "PUT", body: { build: payload } });
    $("ed-status").textContent = "Saved";
    return true;
  } catch (err) { $("ed-error").textContent = err.message; return false; }
}

function addAssistant() {
  window.location.hash = "#/start";
}

async function submitReceptionist(event) {
  event.preventDefault();
  const submit = $("start-submit");
  submit.disabled = true;
  $("start-error").textContent = "";
  const value = (id) => $(id).value.trim();
  try {
    const item = await apiJSON("/api/assistants/receptionist", { method: "POST", body: {
      business: value("st-business"), trade: $("st-trade").value, services: value("st-services"),
      not_services: value("st-not"), towns: value("st-towns"), hours: value("st-hours"),
      reply_time: value("st-reply"), emergency: value("st-emergency"), pricing: value("st-pricing"),
    } });
    openBoothAfterLoad = true;   // straight to a test chat, so they see it work first
    window.location.replace(`#/build/${encodeURIComponent(item.id)}`);
    toast("Your receptionist is ready to test. Ask it what a customer would.", 6000);
  } catch (err) {
    $("start-error").textContent = err.message;
    submit.disabled = false;
  }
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
    label.textContent = step.label;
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
  $("next-btn").textContent = state.step === STEPS.length - 2 ? "Review" : (step.kind === "box" ? "Open review" : "Next");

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
    const missing = Object.entries(r.steps).filter(([, ok]) => !ok).map(([k]) => STEPS.find((s) => s.id === k).label.toLowerCase());
    note.textContent = missing.length
      ? `Almost there. Still to do: ${missing.join(", ")}. You can review it now and finish later.`
      : "Everything's set. Your AI assistant is ready!";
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
      set({ knowledge }, "Removed");
    });
    li.append(kind, label, rm);
    return li;
  }));
  if (!state.knowledge.length) {
    const li = document.createElement("li");
    li.className = "muted small empty";
    li.textContent = "Nothing added yet. Start with the questions customers ask you most.";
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
  $("ready-text").textContent = next ? `Next: ${next.title.toLowerCase()}` : "Ready to review!";
  const base = find("bases", state.base);
  $("bench-hint").textContent = base ? `${base.name} · ${base.tagline}` : "Choose a job to get started";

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
      starter.length ? `Job set: ${item.name}. We added ${starter.length} skills that usually go with it.` : `Job changed to ${item.name}`);
  } else if (source === "personalities") {
    set({ personality: item.id }, `Personality: ${item.name}`);
  } else if (source === "skills") {
    const on = state.skills.includes(item.id);
    if (!on && state.skills.length >= CAT.pricing.max_skills) {
      toast(`You can pick up to ${CAT.pricing.max_skills} skills.`);
      return;
    }
    set({ skills: on ? state.skills.filter((s) => s !== item.id) : [...state.skills, item.id] },
      on ? `Removed: ${item.name}` : `Added: ${item.name}`);
  } else if (source === "guardrails") {
    if (item.locked) { toast("That one's always on. It keeps your customers safe."); return; }
    const on = state.guardrails.includes(item.id);
    set({ guardrails: on ? state.guardrails.filter((g) => g !== item.id) : [...state.guardrails, item.id] },
      on ? `Rule off: ${item.name}` : `Rule on: ${item.name}`);
  }
}

function goTo(i) {
  if (STEPS[i].kind === "box") { set({ step: i }); openBox(); return; }
  set({ step: Math.min(Math.max(i, 0), STEPS.length - 1) });
}

function randomName() {
  const choices = NAME_IDEAS.filter((n) => n !== state.name);   // never "roll" the same name twice in a row
  const name = choices[Math.floor(Math.random() * choices.length)];
  set({ name }, `Say hi to ${name}!`);
}

// ------------------------------------------------------------------ AI plumbing
let aiAvailable = false;
const buildPayload = () => ({
  name: state.name, base: state.base, personality: state.personality, skills: state.skills,
  knowledge: state.knowledge, guardrails: state.guardrails, integrations: state.integrations,
});

async function postJSON(path, body) {
  return apiJSON(path, { method: "POST", body });
}

async function checkAI() {
  try { aiAvailable = !!(await (await fetch("/api/ai")).json()).available; } catch (_) { aiAvailable = false; }
  $("ai-pill").textContent = aiAvailable ? "Live AI" : "Practice mode";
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
const TECH_HELLO = "Hi! I can help you pick the right setup. What kind of business do you have, and what do customers ask you about most?";
const TECH_STARTERS = ["I run a hair salon", "I sell things online", "I tutor students", "What are rules for?"];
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
  head.innerHTML = `${window.icon("lines", 16)}<b>Suggested setup</b>`;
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
  row("Job", names("bases", [sg.base]));
  row("Personality", names("personalities", sg.personality ? [sg.personality] : []));
  row("Skills", names("skills", sg.skills));
  row("Rules", names("guardrails", sg.guardrails));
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
    guardrails: sg.guardrails, name: state.name || sg.name || "",
  }, "Done! Your assistant is set up. Take a look.");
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
    const out = await postJSON("/api/tech", { build: buildPayload(), messages, assistant_id: assistantId });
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
let boothAssistantId = null;
let waitlistIntegration = null;

function personaWrap(text) {
  const p = find("personalities", state.personality);
  if (!p) return text;
  if (p.id === "concise") {
    // Keep it short, but never drop a follow-up question (e.g. the human handoff offer).
    const parts = text.split(/(?<=[.!?])\s/);
    const question = parts.find((s, i) => i > 0 && s.endsWith("?"));
    return question ? `${parts[0]} ${question}` : parts[0];
  }
  // Rotate natural lead-ins (sometimes none) so practice replies don't all start the same way.
  const leads = PRACTICE_LEADS[p.id] || [""];
  practiceTurn = (practiceTurn + 1) % leads.length;
  return `${leads[practiceTurn]}${text}`;
}

const PRACTICE_LEADS = {
  friendly: [""],
  professional: ["Of course. ", "", "Good question. ", "Happy to clarify. "],
  playful: ["Ooh, I know this one. ", "", "Easy one! ", "Ask and you shall receive: "],
};
let practiceTurn = -1;

// Offline fallback: a rule-based stand-in that also reports which parts it used.
function simulateReply(msg) {
  const sig = { used_knowledge: [], skills_used: [], guardrails_triggered: [] };
  const base = find("bases", state.base);
  if (!base) return { reply: "Choose my job first so I know what to do!", signals: sig };
  const text = msg.toLowerCase();
  const words = text.match(/[a-z]{4,}/g) || [];
  const hitIndex = state.knowledge.findIndex((k) => words.some((w) => (k.label + " " + k.text).toLowerCase().includes(w)));
  if (hitIndex >= 0) {
    sig.used_knowledge.push(hitIndex + 1);
    if (state.skills.includes("answer_questions")) sig.skills_used.push("answer_questions");
    return { reply: personaWrap(state.knowledge[hitIndex].text.replace(/\s+/g, " ").slice(0, 180)), signals: sig };
  }
  if (/\b(book|appointment|schedule|reschedul|meeting|tuesday|monday|friday)\w*/.test(text) && state.skills.includes("bookings")) {
    sig.skills_used.push("bookings");
    return { reply: personaWrap("I can collect your appointment request, but I can't check availability or book it. What day and time would you like to request?"), signals: sig };
  }
  if (/\b(price|cost|how much)\b/.test(text) && !state.knowledge.some((k) => k.type === "prices")) {
    return { reply: "I don't know your prices yet. Add a price list in the Info step and I'll answer this.", signals: sig };
  }
  if (/\b(doctor|lawyer|invest|diagnos|medical|legal)\w*/.test(text) && state.guardrails.includes("no_advice")) {
    sig.guardrails_triggered.push("no_advice");
    return { reply: "I can't give medical, legal, or financial advice, but I can point you to someone who can.", signals: sig };
  }
  const handoff = state.skills.includes("answer_questions") || state.guardrails.includes("handoff_when_unsure");
  if (/\b(real person|human|someone)\b/.test(text) && handoff) {
    if (state.skills.includes("answer_questions")) sig.skills_used.push("answer_questions");
    if (state.guardrails.includes("handoff_when_unsure") && !state.skills.includes("answer_questions")) sig.guardrails_triggered.push("handoff_when_unsure");
    return { reply: personaWrap("This practice chat can't contact the business for you. Please use the business's usual contact method to reach a person."), signals: sig };
  }
  if (state.guardrails.includes("on_topic")) {
    sig.guardrails_triggered.push("on_topic");
    if (state.guardrails.includes("handoff_when_unsure")) sig.guardrails_triggered.push("handoff_when_unsure");
    else if (state.skills.includes("answer_questions")) sig.skills_used.push("answer_questions");
    return { reply: personaWrap(`I'm not sure about that one.${handoff ? " Please use the business's usual contact method if you'd like a person to help." : " Could you ask me something about our business?"}`), signals: sig };
  }
  return { reply: personaWrap(base.greeting), signals: sig };
}

function partTiles() {
  const peds = [];
  state.knowledge.forEach((k, i) => peds.push({ key: `k:${i + 1}`, icon: "backpack", label: k.label || find("knowledge_types", k.type).name, kind: "knowledge" }));
  state.skills.forEach((id) => { const s = find("skills", id); if (s) peds.push({ key: `s:${id}`, icon: s.icon, label: s.name, kind: "skill" }); });
  state.guardrails.forEach((id) => { const g = find("guardrails", id); if (g) peds.push({ key: `g:${id}`, icon: "shield", label: g.name, kind: "guardrail" }); });
  return peds;
}

function renderPartTiles() {
  const board = $("part-tiles");
  const peds = partTiles();
  board.replaceChildren(...peds.map((p) => {
    const el = document.createElement("div");
    el.className = `part-tile ${p.kind}`;
    el.dataset.key = p.key;
    el.innerHTML = `<span class="tile-light" aria-hidden="true"></span><span class="tile-icon">${window.icon(p.icon, 18)}</span><span class="tile-label"></span>`;
    el.querySelector(".tile-label").textContent = p.label;
    return el;
  }));
  if (!peds.length) {
    const empty = document.createElement("p");
    empty.className = "tiles-empty";
    empty.textContent = "Nothing to show yet. Add some skills and info first.";
    board.append(empty);
  }
}

function lightParts(signals) {
  const keys = [
    ...(signals.used_knowledge || []).map((n) => `k:${n}`),
    ...(signals.skills_used || []).map((id) => `s:${id}`),
    ...(signals.guardrails_triggered || []).map((id) => `g:${id}`),
  ];
  keys.forEach((key) => {
    const el = $("part-tiles").querySelector(`[data-key="${CSS.escape(key)}"]`);
    if (!el) return;
    el.classList.remove("lit");
    void el.offsetWidth;
    el.classList.add("lit");
    setTimeout(() => el.classList.remove("lit"), 2600);
  });
}

function renderBooth() {
  const base = find("bases", state.base);
  $("booth-title").textContent = state.name || (base ? `Your ${base.name}` : "Your AI assistant");
  $("booth-pill").textContent = aiAvailable ? "Live AI" : "Practice mode";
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
  $("booth-samples").replaceChildren(...(base ? base.sample_questions : []).map((r) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "chip sample";
    b.innerHTML = `${window.icon("bubble", 14)}<span></span>`;
    b.querySelector("span").textContent = r;
    b.addEventListener("click", () => sendBooth(r));
    return b;
  }));
}

function openBooth() {
  if (!state.base) { toast("Choose a job first, then take it for a test drive."); goTo(0); return; }
  if (boothAssistantId !== assistantId) {
    boothItems = [];
    boothAssistantId = assistantId;
  }
  $("box-overlay").hidden = true;
  window.renderFigure($("booth-figure"), state, CAT, null, false);
  renderPartTiles();
  renderBooth();
  $("booth").hidden = false;
  document.body.classList.add("no-scroll");
  $("booth-input").focus();
}

function closeBooth() {
  $("booth").hidden = true;
  document.body.classList.remove("no-scroll");
  if (boothFromShelf) {
    boothFromShelf = false;
    window.location.hash = "#/shelf";
  }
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
      out = await postJSON("/api/demo", { build: buildPayload(), messages, assistant_id: assistantId });
      if (out.limit_reached) {
        const notice = out.notice;
        out = { ...simulateReply(text), notice };
      }
    } catch (err) {
      if (err.fallback) {
        out = simulateReply(text);
        out.notice = "The AI isn't available right now, so these are practice replies.";
      } else {
        out = { ...simulateReply(text), notice: err.message };
      }
    }
  }
  if (!aiAvailable) {
    await new Promise((r) => setTimeout(r, REDUCED ? 0 : 450));
    out = simulateReply(text);
    out.notice = "The AI isn't available right now, so these are practice replies.";
  }
  boothBusy = false;
  if (out) {
    boothItems.push({ who: "agent", text: out.reply });
    if (out.notice) boothItems.push({ who: "agent", text: out.notice, note: true });
  }
  boothItems = boothItems.slice(-30);
  renderBooth();
  if (out) lightParts(out.signals || {});
}

function openWaitlistDialog(item) {
  waitlistIntegration = item;
  $("waitlist-title").textContent = `Join the waitlist for ${item.name}`;
  $("waitlist-copy").textContent = "This connection isn't available yet. Leave your email and we'll let you know once when it launches.";
  $("waitlist-email").value = currentUser ? currentUser.email : "";
  $("waitlist-error").textContent = "";
  $("waitlist-dialog").showModal();
}

async function submitWaitlistRequest() {
  if (!waitlistIntegration) {
    toast("Choose a connection first.");
    return;
  }
  const email = $("waitlist-email").value.trim();
  if (!email || !$("waitlist-email").reportValidity()) return;
  const button = $("waitlist-submit");
  button.disabled = true;
  try {
    await postJSON("/api/waitlist", {
      email,
      integration_id: ["calendar", "payments"].includes(waitlistIntegration.id)
        ? waitlistIntegration.id : "other",
    });
    $("waitlist-dialog").close();
    toast("You're on the waitlist.");
  } catch (err) {
    $("waitlist-error").textContent = err.message;
  } finally {
    button.disabled = false;
  }
}

// ------------------------------------------------------------------ the box
function openBox() {
  const base = find("bases", state.base);
  const p = find("personalities", state.personality);
  window.renderFigure($("box-figure"), state, CAT, null, false);
  $("box-name").textContent = state.name || (base ? `My ${base.name}` : "My AI Assistant");
  $("box-sub").textContent = [base && base.tagline, p && `${p.name} personality`].filter(Boolean).join(" · ") || "Build in progress";
  const inc = [
    ...state.skills.map((id) => find("skills", id).name),
    state.knowledge.length && `${state.knowledge.length} piece${state.knowledge.length > 1 ? "s" : ""} of info`,
    `${state.guardrails.length} rules`,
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
  const blob = new Blob([JSON.stringify({ deskflyai: 1, build: data, monthly_usd: quote().total }, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${(state.name || "agent").replace(/[^a-z0-9]+/gi, "-").toLowerCase()}.deskflyai.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// ------------------------------------------------------------------ toast
let toastTimer = null;
function toast(msg, ms = 2200) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), ms);
}

// ------------------------------------------------------------------ wiring
document.addEventListener("DOMContentLoaded", async () => {
  $("dice-btn").innerHTML = window.icon("dice", 18);
  $("tech-close").innerHTML = window.icon("x", 16);
  try {
    CAT = await (await fetch("/api/catalog")).json();
  } catch (_) {
    $("auth-view").hidden = false;
    showAuthError("Couldn't load Circuit11 AI. Refresh to try again.");
    return;
  }

  $("tab-login").addEventListener("click", () => setAuthMode("login"));
  $("tab-signup").addEventListener("click", () => setAuthMode("signup"));
  $("auth-forgot").addEventListener("click", () => setAuthMode("forgot"));
  $("auth-back").addEventListener("click", () => {
    resetToken = null;
    setAuthMode("login");
    if (window.location.hash.startsWith("#/reset")) window.location.hash = "#/login";
  });
  $("auth-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    showAuthError();
    $("auth-submit").disabled = true;
    try {
      if (authMode === "forgot") {
        const out = await apiJSON("/api/auth/forgot", { method: "POST", body: { email: $("auth-email").value } });
        $("auth-ok").textContent = out.message;
        return;
      }
      const result = authMode === "reset"
        ? await apiJSON("/api/auth/reset", { method: "POST", body: { token: resetToken || "", password: $("auth-password").value } })
        : await apiJSON(authMode === "signup" ? "/api/auth/signup" : "/api/auth/login", {
          method: "POST",
          body: { email: $("auth-email").value, password: $("auth-password").value },
        });
      if (authMode === "reset") { resetToken = null; setAuthMode("login"); toast("Password changed. You're logged in."); }
      currentUser = result.user;
      $("auth-password").value = "";
      const demo = takeDemo();
      window.location.hash = demo ? `#/new/${encodeURIComponent(demo)}` : "#/shelf";
      route();
    } catch (err) {
      showAuthError(err.message);
    } finally {
      $("auth-submit").disabled = false;
    }
  });
  $("verify-resend").addEventListener("click", async () => {
    $("verify-resend").disabled = true;
    try {
      const out = await apiJSON("/api/auth/verify/resend", { method: "POST", body: {} });   // a body makes the API header go along
      toast(out.message, 4000);
      if (out.verified) $("verify-banner").hidden = true;
    } catch (err) {
      toast(err.message, 5000);
    } finally {
      $("verify-resend").disabled = false;
    }
  });
  $("add-btn").addEventListener("click", addAssistant);
  $("ed-save").addEventListener("click", saveEdit);
  $("ed-test").addEventListener("click", async () => { if (await saveEdit()) { boothFromShelf = false; openBooth(); } });
  $("ed-site").addEventListener("click", async () => { if (await saveEdit()) openLaunch(assistantId, state.name); });
  $("sample-btn").addEventListener("click", addSample);
  $("start-form").addEventListener("submit", submitReceptionist);
  $("to-shelf").addEventListener("click", async (event) => {
    event.preventDefault();
    await saveNow();
    window.location.hash = "#/shelf";
  });
  $("delete-account-open").addEventListener("click", () => {
    $("delete-password").value = "";
    $("delete-error").textContent = "";
    $("delete-dialog").showModal();
    $("delete-password").focus();
  });
  $("delete-cancel").addEventListener("click", () => $("delete-dialog").close());
  $("delete-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("delete-confirm").disabled = true;
    try {
      await apiJSON("/api/account", { method: "DELETE", body: { password: $("delete-password").value } });
      $("delete-dialog").close();
      currentUser = null;
      assistantId = null;
      state = null;
      window.location.hash = "#/login";
      toast("Your account and assistants were deleted.", 5000);
    } catch (err) {
      $("delete-error").textContent = err.message;
    } finally {
      $("delete-confirm").disabled = false;
      $("delete-password").value = "";
    }
  });
  $("logout-btn").addEventListener("click", async () => {
    try {
      await apiJSON("/api/auth/logout", { method: "POST", body: {} });
      currentUser = null;
      assistantId = null;
      window.location.hash = "#/login";
      route();
    } catch (err) { toast(err.message); }
  });
  window.addEventListener("hashchange", route);

  $("back-btn").addEventListener("click", () => goTo(state.step - 1));
  $("next-btn").addEventListener("click", () => goTo(state.step + 1));
  $("agent-name").addEventListener("input", (event) => {
    state.name = event.target.value.slice(0, 40);
    queueSave();
    figureKeys = window.renderFigure($("figure"), state, CAT, figureKeys, false);
  });
  $("dice-btn").addEventListener("click", randomName);

  $("knowledge-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = $("k-text").value.trim();
    if (!text) { toast("Add something for it to know first."); return; }
    if (state.knowledge.length >= CAT.pricing.max_knowledge) { toast("You've added the most info allowed."); return; }
    const label = $("k-label").value.trim();
    set({ knowledge: [...state.knowledge, { type: selectedKnowledgeType, label, text }] }, "Info added");
    $("k-label").value = "";
    $("k-text").value = "";
  });

  $("tech-open").addEventListener("click", () => ($("tech").hidden ? openTech() : closeTech()));
  $("tech-close").addEventListener("click", closeTech);
  $("tech-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = $("tech-input").value.trim();
    $("tech-input").value = "";
    sendTech(text);
  });
  $("booth-open").addEventListener("click", openBooth);
  $("box-try-btn").addEventListener("click", openBooth);
  $("booth-close").addEventListener("click", closeBooth);
  $("booth-box").addEventListener("click", () => { closeBooth(); goTo(STEPS.length - 1); });
  $("booth-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = $("booth-input").value.trim();
    $("booth-input").value = "";
    sendBooth(text);
  });
  $("waitlist-close").innerHTML = window.icon("x", 16);
  $("waitlist-close").addEventListener("click", () => $("waitlist-dialog").close());
  $("waitlist-cancel").addEventListener("click", () => $("waitlist-dialog").close());
  $("waitlist-submit").addEventListener("click", submitWaitlistRequest);

  $("take-home-btn").addEventListener("click", async () => {
    await saveNow();
    closeBox();
    openLaunch(assistantId, state.name);
  });
  $("download-btn").addEventListener("click", downloadBuild);
  $("close-box-btn").addEventListener("click", closeBox);
  $("box-overlay").addEventListener("click", (event) => { if (event.target.id === "box-overlay") closeBox(); });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!$("booth").hidden) closeBooth();
    else if (!$("box-overlay").hidden) closeBox();
    else if (!$("tech").hidden) closeTech();
    else if ($("waitlist-dialog").open) $("waitlist-dialog").close();
  });

  setAuthMode("login");
  try {
    currentUser = (await apiJSON("/api/me")).user;
  } catch (_) {
    currentUser = null;
  }
  if (!window.location.hash) window.location.hash = currentUser ? "#/shelf" : "#/login";
  await route();
});
