// "Put it on your website": the launch panel. Uses helpers from app.js ($, apiJSON, toast,
// loadShelf, saveNow, sanitize, find, currentUser). All text goes in via textContent.
"use strict";

let launchId = null;

function lEl(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

function lButton(text, cls, onClick) {
  const b = lEl("button", cls || "btn", text);
  b.type = "button";
  b.addEventListener("click", async () => {
    b.disabled = true;
    try { await onClick(b); } catch (err) { toast(err.message); } finally { b.disabled = false; }
  });
  return b;
}

function lSection(title, ...children) {
  const sec = lEl("section", "launch-sec");
  if (title) sec.append(lEl("h3", null, title));
  sec.append(...children.filter(Boolean));
  return sec;
}

function websitesBox(values) {
  const box = lEl("textarea", "launch-sites");
  box.rows = 3;
  box.placeholder = "*.mysalon.com\nmysalon.com/checkout\nmysalon.com/about-us";
  box.setAttribute("aria-label", "Your website addresses or page links, one per line");
  box.value = (values || []).join("\n");
  return box;
}

// How to say where the chat goes: a whole site, every subdomain, or only certain pages.
function sitesHelp() {
  const wrap = lEl("div", "launch-sites-help muted small");
  wrap.append(lEl("p", null, "Put one per line. The chat only shows up where you list it."));
  const list = lEl("ul");
  [["mysalon.com", "every page on your site"],
   ["*.mysalon.com", "every page, including www.mysalon.com, shop.mysalon.com, and so on"],
   ["mysalon.com/checkout", "only that page (and pages under it, like /checkout/payment)"]]
    .forEach(([ex, what]) => {
      const li = lEl("li");
      li.append(lEl("code", null, ex), document.createTextNode(` — ${what}`));
      list.append(li);
    });
  wrap.append(list);
  return wrap;
}

const siteLines = (box) => box.value.split("\n").map((s) => s.trim()).filter(Boolean);

async function copyText(text, what) {
  try { await navigator.clipboard.writeText(text); toast(`${what} copied`); }
  catch (_) { toast("Couldn't copy automatically. Select the text and copy it."); }
}

function copyRow(value, what, multiline) {
  const row = lEl("div", "launch-copy");
  const field = lEl(multiline ? "textarea" : "input", "mono");
  field.readOnly = true;
  field.value = value;
  if (multiline) field.rows = 3;
  field.setAttribute("aria-label", what);
  field.addEventListener("focus", () => field.select());
  row.append(field, lButton("Copy", "btn small", () => copyText(value, what)));
  return row;
}

async function openLaunch(id, name) {
  launchId = id;
  $("launch-title").textContent = `Put ${name || "your assistant"} on your website`;
  $("launch-close").innerHTML = window.icon("x", 16);
  $("launch-overlay").hidden = false;
  document.body.classList.add("no-scroll");
  $("launch-body").replaceChildren(lEl("p", "muted", "Loading…"));
  try {
    const pub = await apiJSON(`/api/assistants/${encodeURIComponent(id)}/publication`);
    if (pub.published) renderManage(pub);
    else renderSetup(await apiJSON(`/api/assistants/${encodeURIComponent(id)}/launch-check`));
  } catch (err) {
    $("launch-body").replaceChildren(lEl("p", "error", err.message));
  }
}

function closeLaunch() {
  $("launch-overlay").hidden = true;
  document.body.classList.remove("no-scroll");
  launchId = null;
  if (typeof loadShelf === "function" && !$("shelf-view").hidden) loadShelf().catch(() => {});
}

// ------------------------------------------------------------------ not live yet
function renderSetup(check) {
  const body = $("launch-body");
  const id = launchId;
  if (!check.ready) {
    const list = lEl("ul", "launch-problems");
    check.problems.forEach((p) => list.append(lEl("li", null, p)));
    body.replaceChildren(lSection("Almost ready", lEl("p", "muted", "Finish these first, then come back here:"), list,
      lButton("Customize it", "btn", () => { closeLaunch(); window.location.hash = `#/build/${encodeURIComponent(id)}`; })));
    return;
  }
  const sites = websitesBox([]);
  const step1 = lSection("1. Where will the chat appear?",
    sitesHelp(), sites,
    lEl("p", "muted tiny", "You can leave this empty and use the ready-made chat page instead (you'll get its link next)."));

  const codeArea = lEl("div", "launch-code");
  const sendBtn = lButton("Email me a code", "btn", async () => {
    const out = await apiJSON(`/api/assistants/${encodeURIComponent(id)}/launch/send-code`, { method: "POST", body: {} });
    const code = lEl("input", "mono");
    code.autocomplete = "one-time-code";
    code.placeholder = "Paste the code from your email";
    code.setAttribute("aria-label", "Confirmation code");
    codeArea.replaceChildren(
      lEl("p", "ok", `We sent a code to ${out.to}. It works for 10 minutes.`),
      code,
      lButton("Confirm and put it online", "btn", async () => {
        if (!code.value.trim()) { toast("Paste the code from your email first."); return; }
        const pub = await apiJSON(`/api/assistants/${encodeURIComponent(id)}/launch`,
          { method: "POST", body: { code: code.value.trim(), allowed_websites: siteLines(sites) } });
        toast("It's online! Copy the code below into your website.");
        renderManage({ published: true, ...pub });
      }));
    code.focus();
  });
  const step2 = lSection("2. Confirm it's you",
    lEl("p", "muted small", "We'll email a one-time code to make sure you want this assistant talking to real customers."),
    check.email_ready ? sendBtn : lEl("p", "error", "Email isn't set up on this server yet, so we can't send a code."),
    codeArea);
  const plan = lEl("p", "muted tiny", "Free: up to 50 customer messages a month. Your setup is frozen when it goes " +
    "online, so changes in the workshop reach customers only when you choose \"Update live version\".");
  body.replaceChildren(step1, step2, plan);
}

// ------------------------------------------------------------------ live
function renderManage(pub) {
  const body = $("launch-body");
  const id = launchId;
  const url = (path) => `/api/assistants/${encodeURIComponent(id)}/${path}`;
  const live = pub.status === "live";

  const status = lEl("div", "launch-status");
  status.append(lEl("span", `pill ${live ? "live" : ""}`, live ? "Live" : "Paused"),
    lEl("span", "muted small", `Version ${pub.version} · updated ${new Intl.DateTimeFormat(undefined,
      { dateStyle: "medium", timeStyle: "short" }).format(new Date(pub.updated_at * 1000))}`));

  const u = pub.usage;
  const meter = lEl("div", "launch-meter");
  const fill = lEl("span");
  fill.style.setProperty("--pct", `${Math.min(100, Math.round((100 * u.used) / Math.max(1, u.limit)))}%`);
  meter.append(fill);
  const usage = lSection("This month", lEl("p", "small", `${u.used} of ${u.limit} customer messages used`), meter,
    u.daily_limit_reached ? lEl("p", "usage-nudge", "It hit today's daily limit, so customers are asked to try again " +
      "tomorrow or contact you directly. This protects you from a sudden flood of messages." +
      (u.limit <= 50 ? " Upgrading raises the daily limit." : "")) : null,
    u.used >= u.limit ? lEl("p", "usage-nudge out", "You're out of messages this month. Customers are asked to contact " +
      "you directly" + (u.limit <= 50 ? ". Upgrade from your shelf for 2,000 a month." : " until next month.")) :
    u.used >= 0.8 * u.limit ? lEl("p", "usage-nudge", `Only ${u.left} left this month.` +
      (u.limit <= 50 ? " Upgrade from your shelf for 2,000 a month." : "")) : null,
    u.limit <= 50 ? lEl("p", "muted tiny", "Free plan. Upgrade from your shelf for 2,000 messages a month.") : null);

  const snippet = installSection(pub, id);

  const page = lSection("Or share the ready-made chat page",
    lEl("p", "muted small", "Link to it from Instagram, Google, a QR code, or an email."),
    copyRow(pub.hosted_url, "Chat page link", false));
  const open = lEl("a", "text-action", "Open the chat page");
  open.href = pub.hosted_url;
  open.target = "_blank";
  open.rel = "noopener";
  page.append(open);

  const sites = websitesBox(pub.allowed_origins);
  const sitesSec = lSection("Where the chat shows up", sitesHelp(), sites,
    lButton("Save websites", "btn small", async () => {
      const out = await apiJSON(url("publication"), { method: "PUT", body: { allowed_websites: siteLines(sites) } });
      toast("Saved. The chat follows the new list right away.");
      renderManage({ published: true, ...out });
    }));

  const actions = lEl("div", "launch-actions");
  actions.append(
    lButton("Update live version", "btn", async () => {
      if (typeof saveNow === "function") await saveNow();
      const out = await apiJSON(url("publish"), { method: "POST", body: {} });
      toast(`Customers now see version ${out.version}`);
      renderManage({ published: true, ...out });
    }),
    lButton(live ? "Pause" : "Resume", "btn ghost", async () => {
      const out = await apiJSON(url("publication"), { method: "PUT", body: { status: live ? "paused" : "live" } });
      toast(live ? "Paused. Customers will be asked to contact you directly." : "It's live again");
      renderManage({ published: true, ...out });
    }),
    lButton("New key", "btn ghost", async () => {
      if (!window.confirm("Make a new key? The current website code and chat link stop working until you replace them.")) return;
      const out = await apiJSON(url("publication/new-key"), { method: "POST", body: {} });
      toast("New key made. Paste the new website code into your site.");
      renderManage({ published: true, ...out });
    }),
    lButton("Take it off my website", "btn ghost danger", async () => {
      if (!window.confirm("Take this assistant offline? The chat bubble and chat page stop working right away.")) return;
      await apiJSON(url("publication"), { method: "DELETE", body: {} });
      toast("Taken offline. It's back on your shelf.");
      renderSetup(await apiJSON(url("launch-check")));
    }),
  );
  const asked = lSection("What customers asked", lEl("p", "muted small", "Loading…"));
  loadQuestions(id, asked);
  const inbox = lSection("Messages from customers", lEl("p", "muted small", "Loading…"));
  loadMessages(id, inbox);
  body.replaceChildren(status, usage, inbox, asked, snippet, page, sitesSec,
    lSection("Changes", lEl("p", "muted small", "Customers see the version you put online. Edits in the workshop " +
      "reach them when you press \"Update live version\"."), actions));
}

// ------------------------------------------------------------------ one-time install
// Pick the website builder and how to get the steps (email or on screen); only then does anything get sent.
function installSection(pub, id) {
  const area = lEl("div", "install");
  area.append(lEl("p", "muted small", "Loading…"));
  Promise.all([apiJSON("/api/install/platforms"), apiJSON("/api/assistants")])
    .then(([p, a]) => renderInstall(area, pub, id, p.platforms, a.assistants.filter((x) => x.website)))
    .catch((err) => area.replaceChildren(lEl("p", "error small", err.message)));
  return lSection("Add the chat bubble to your website",
    lEl("p", "muted small", "You only do this once. After that, you pick which pages show the chat right here. " +
      "The bubble matches your site's colors, font, and button shape on its own."), area,
    installCheck(id));
}

// "Check if it's working": the widget reports in each time it loads, so after the owner opens their site we
// can tell them it's hooked up. Keeps checking for about a minute so they have time to open the site.
function installCheck(id) {
  const box = lEl("div", "install-check");
  const result = lEl("p", "small");
  result.setAttribute("aria-live", "polite");
  let timer = null;
  const ago = (t) => {
    const s = Math.max(0, Math.round(Date.now() / 1000 - t));
    return s < 90 ? "just now" : s < 5400 ? `${Math.round(s / 60)} minutes ago` :
      new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(t * 1000));
  };
  const show = (out) => {
    const good = out.seen.filter((x) => x.allowed);
    const stray = out.seen.filter((x) => !x.allowed);
    if (good.length) {
      result.className = "ok small";
      result.textContent = `It's working! We saw it on ${good[0].origin} ${ago(good[0].last_seen)}.`;
    } else if (stray.length) {
      result.className = "error small";
      result.textContent = `We found the code on ${stray[0].origin}, but that site isn't in your list under ` +
        "\"Where the chat shows up\". Add it there and the chat will appear.";
    } else {
      result.className = "muted small";
      result.textContent = "Not yet. Open your website in another tab (refresh it if it's already open). " +
        "We'll keep checking for a minute.";
    }
    return good.length > 0;
  };
  const check = lButton("Check if it's working", "btn small", async () => {
    clearInterval(timer);
    const url = `/api/assistants/${encodeURIComponent(id)}/install/check`;
    if (show(await apiJSON(url))) return;
    let tries = 0;
    timer = setInterval(async () => {
      if (++tries > 12 || launchId !== id) {
        clearInterval(timer);
        if (launchId === id && !result.classList.contains("ok") && !result.classList.contains("error")) {
          result.textContent = "We still haven't seen it. Check the code was saved and your site was published, then try again.";
        }
        return;
      }
      try { if (show(await apiJSON(url))) clearInterval(timer); } catch (_) { clearInterval(timer); }
    }, 5000);
  });
  box.append(check, result);
  return box;
}

function renderInstall(area, pub, id, platforms, liveAssistants) {
  const choose = lEl("select", "install-platform");
  choose.id = "install-platform";
  const blank = new Option("Choose one…", "");
  blank.disabled = true;
  blank.selected = true;
  choose.append(blank, ...platforms.map((p) => new Option(p.name, p.id)));
  const chooseLabel = lEl("label", "install-label", "What is your website built with?");
  chooseLabel.htmlFor = choose.id;

  const how = lEl("fieldset", "install-how");
  how.append(lEl("legend", "install-label", "How do you want the steps?"));
  const radios = [["email", "Email me the instructions"], ["manual", "I'll paste it in myself"]].map(([value, text]) => {
    const label = lEl("label", "install-option");
    const radio = lEl("input");
    radio.type = "radio";
    radio.name = "install-how";
    radio.value = value;
    label.append(radio, document.createTextNode(` ${text}`));
    how.append(label);
    return radio;
  });

  const detail = lEl("div", "install-detail");
  const show = () => {
    const guide = platforms.find((p) => p.id === choose.value);
    const method = (radios.find((r) => r.checked) || {}).value;
    if (!guide || !method) {
      detail.replaceChildren(lEl("p", "muted tiny", "Choose both to continue."));
      return;
    }
    detail.replaceChildren(...(method === "email" ? emailChoice(guide, id, liveAssistants) : manualSteps(guide, pub)));
  };
  choose.addEventListener("change", show);
  radios.forEach((r) => r.addEventListener("change", show));
  show();
  area.replaceChildren(chooseLabel, choose, how, detail);
}

function emailChoice(guide, id, liveAssistants) {
  const agent = lEl("select", "install-agent");
  agent.id = "install-agent";
  liveAssistants.forEach((a) => agent.append(new Option(a.build.name || "Untitled assistant", a.id, false, a.id === id)));
  const agentLabel = lEl("label", "install-label", "Which assistant?");
  agentLabel.htmlFor = agent.id;
  const result = lEl("p", "small");
  result.setAttribute("aria-live", "polite");
  const send = lButton("Send the instructions", "btn", async () => {
    const out = await apiJSON(`/api/assistants/${encodeURIComponent(agent.value)}/install/email`,
      { method: "POST", body: { platform: guide.id } });
    result.className = "ok small";
    result.textContent = `Sent to ${out.to}. Open it on the computer you use to edit your website.`;
  });
  return [agentLabel, agent, lEl("p", "muted tiny", `We'll email you the code and the ${guide.name} steps.`), send, result];
}

function manualSteps(guide, pub) {
  const steps = lEl("ol", "install-steps");
  guide.steps.forEach((s) => steps.append(lEl("li", null, s)));
  return [lEl("p", "small", "The code to paste:"), copyRow(pub.embed_snippet, "Website code", true),
    lEl("p", "small", `Steps for ${guide.name}:`), steps,
    guide.note ? lEl("p", "muted tiny", guide.note) : null,
    lEl("p", "muted tiny", "If the bubble doesn't show up, your site's security settings may block it: ask your " +
      `web designer to allow ${new URL(pub.hosted_url).origin}.`)].filter(Boolean);
}

// ------------------------------------------------------------------ messages customers left
async function loadMessages(id, section) {
  const heading = section.querySelector("h3");
  let box;
  try { box = await apiJSON(`/api/assistants/${encodeURIComponent(id)}/messages`); }
  catch (err) { section.replaceChildren(heading, lEl("p", "error small", err.message)); return; }
  const parts = [heading];
  if (!box.enabled) {
    parts.push(lEl("p", "muted small", box.skill_in_workshop
      ? "\"Pass to a person\" is on in the workshop. Press \"Update live version\" so customers can leave you a message."
      : "Want customers to leave their name and number when it can't help? Add the \"Pass to a person\" skill in " +
        "the workshop, then press \"Update live version\"."));
  } else if (!box.items.length) {
    parts.push(lEl("p", "muted small", "No messages yet. When customers leave one, we email it to you and it shows up here."));
  }
  if (box.items.length) {
    const list = lEl("ul", "q-log");
    box.items.forEach((m) => {
      const item = lEl("li", "q-item");
      const top = lEl("div", "q-top");
      top.append(lEl("span", "q-when", new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" })
        .format(new Date(m.created_at * 1000))), lEl("span", `q-tag${m.emailed ? "" : " missed"}`, m.emailed ? "Emailed to you" : "Email failed"));
      item.append(top, lEl("p", "q-text", `${m.name} · ${m.contact}`), lEl("p", "q-reply", m.message));
      list.append(item);
    });
    parts.push(list, lEl("p", "muted tiny", `Kept for ${box.days} days, then deleted automatically.`),
      lButton("Clear messages", "btn ghost small", async () => {
        if (!window.confirm("Delete these customer messages? This can't be undone.")) return;
        await apiJSON(`/api/assistants/${encodeURIComponent(id)}/messages`, { method: "DELETE", body: {} });
        loadMessages(id, section);
      }));
  }
  section.replaceChildren(...parts);
}

// ------------------------------------------------------------------ question log
async function loadQuestions(id, section) {
  const heading = section.querySelector("h3");
  let log;
  try { log = await apiJSON(`/api/assistants/${encodeURIComponent(id)}/questions`); }
  catch (err) { section.replaceChildren(heading, lEl("p", "error small", err.message)); return; }
  if (!log.total) {
    section.replaceChildren(heading, lEl("p", "muted small", "No questions yet. When customers chat, you'll see " +
      `what they asked here for ${log.days} days.`));
    return;
  }
  const summary = lEl("p", "small", `${log.total} question${log.total === 1 ? "" : "s"} in the last ${log.days} days` +
    (log.unanswered ? `, ${log.unanswered} it couldn't answer.` : ". It answered all of them."));
  const list = lEl("ul", "q-log");
  log.items.forEach((q) => {
    const item = lEl("li", q.answered ? "q-item" : "q-item missed");
    const when = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(q.asked_at * 1000));
    const top = lEl("div", "q-top");
    top.append(lEl("span", "q-when", when), lEl("span", `q-tag${q.answered ? "" : " missed"}`, q.answered ? "Answered" : "Couldn't answer"));
    const details = lEl("details");
    details.append(lEl("summary", null, "Its reply"), lEl("p", "q-reply", q.reply));
    item.append(top, lEl("p", "q-text", q.question), details);
    if (!q.answered) {
      item.append(lButton("Add the answer to its info", "btn small", () => {
        closeLaunch();
        if (typeof openStepAfterLoad !== "undefined") openStepAfterLoad = STEPS.findIndex((s) => s.id === "knowledge");
        window.location.hash = `#/build/${encodeURIComponent(id)}`;
        toast(`Add info that answers: "${q.question.slice(0, 80)}". Then press "Update live version".`, 8000);
      }));
    }
    list.append(item);
  });
  const clear = lButton("Clear this list", "btn ghost small", async () => {
    if (!window.confirm("Delete these customer questions? This can't be undone.")) return;
    await apiJSON(`/api/assistants/${encodeURIComponent(id)}/questions`, { method: "DELETE", body: {} });
    loadQuestions(id, section);
  });
  section.replaceChildren(heading, summary, list,
    lEl("p", "muted tiny", `Kept for ${log.days} days, then deleted automatically.`), clear);
}

document.addEventListener("DOMContentLoaded", () => {
  $("launch-close").addEventListener("click", closeLaunch);
  $("launch-overlay").addEventListener("click", (e) => { if (e.target.id === "launch-overlay") closeLaunch(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("launch-overlay").hidden) closeLaunch(); });
});
