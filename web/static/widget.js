/* Circuit11 AI chat bubble. Businesses paste one line into their website:
 *
 *   <script src="https://YOUR-HOST/static/widget.js" data-deskflyai-key="pk_..." async></script>
 *
 * Bubble mode (default): a chat button in the bottom-right corner opens a chat panel.
 * Page mode (data-mode="page"): fills #cm-root on the hosted chat page.
 *
 * Honesty: the header always says "AI assistant" (this label can't be turned off), a disclosure line
 * opens every chat, and "Talk to a person" hands the conversation to the business's team.
 * Safety: renders inside a shadow root (no clashes with the host site's CSS), all text is set with
 * textContent (never HTML). The conversation id and its secret token live only in memory.
 */
(function () {
  "use strict";
  var script = document.currentScript;
  if (!script) return;
  var key = script.getAttribute("data-deskflyai-key");
  var pageMode = script.getAttribute("data-mode") === "page";
  if (!key) { console.warn("Circuit11 AI: missing data-deskflyai-key"); return; }
  var API = new URL(script.src, location.href).origin;
  var history = [];
  var busy = false;
  var variant = null;   // "a" or "b" while the owner is testing two greetings, otherwise null
  var convo = { id: null, token: null, lastSeen: 0, polling: null, withTeam: false, contactSaved: false };

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function post(path, body) {
    return fetch(API + path, {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify(variant ? Object.assign({ variant: variant }, body) : body),
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) { return { ok: r.ok, status: r.status, data: data }; });
    });
  }

  function remember(data) {
    if (data && data.conversation_id) convo.id = data.conversation_id;
    if (data && data.visitor_token) convo.token = data.visitor_token;
  }

  function mount(profile) {
    var host = pageMode ? document.getElementById("cm-root") : document.createElement("div");
    if (!host) return;
    if (!pageMode) {
      host.setAttribute("data-deskflyai", "");
      document.body.appendChild(host);
      followPages(host, profile.pages);
    }
    var root = host.attachShadow({ mode: "open" });
    var look = pageMode ? null : siteStyle();
    host.style.setProperty("--cm-accent", script.getAttribute("data-color") || (look && look.accent) ||
      profile.color || "#2F6FED");
    if (look) {
      if (look.font) host.style.setProperty("--cm-font", look.font);
      var radii = { square: ["8px", "6px", "3px"], soft: ["18px", "14px", "8px"], round: ["50%", "20px", "999px"] }[look.shape];
      if (radii) {
        host.style.setProperty("--cm-launcher-radius", radii[0]);
        host.style.setProperty("--cm-radius", radii[1]);
        host.style.setProperty("--cm-btn-radius", radii[2]);
      }
    }

    var css = el("link");
    css.rel = "stylesheet";
    css.href = API + "/static/widget.css";
    root.appendChild(css);

    var wrap = el("div", pageMode ? "cm page" : "cm" + (look ? (look.dark ? " cm-dark" : " cm-light") : ""));
    var panel = el("section", "cm-panel");
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", "Chat with " + profile.name + ", an AI assistant");
    if (!pageMode) panel.hidden = true;

    var head = el("header", "cm-head");
    var dot = el("span", "cm-dot");
    dot.setAttribute("aria-hidden", "true");
    var titles = el("div", "cm-titles");
    titles.appendChild(el("b", null, profile.name));
    titles.appendChild(el("span", null, "AI assistant"));
    head.appendChild(dot);
    head.appendChild(titles);
    var personBtn = el("button", "cm-person", "Talk to a person");
    personBtn.type = "button";
    personBtn.addEventListener("click", askForPerson);
    head.appendChild(personBtn);
    if (!pageMode) {
      var close = el("button", "cm-close", "×");
      close.type = "button";
      close.setAttribute("aria-label", "Close chat");
      close.addEventListener("click", function () { toggle(false); });
      head.appendChild(close);
    }

    var log = el("div", "cm-log");
    log.setAttribute("aria-live", "polite");
    var form = el("form", "cm-form");
    var input = el("input");
    input.maxLength = 1000;
    input.placeholder = "Type your message…";
    input.setAttribute("aria-label", "Your message");
    input.autocomplete = "off";
    var send = el("button", "cm-send", "Send");
    send.type = "submit";
    form.appendChild(input);
    form.appendChild(send);

    var foot = null;
    if (!profile.hide_branding) {
      foot = el("a", "cm-foot", "Powered by Circuit11 AI");
      foot.href = "https://ai.circuit11.com";
      foot.target = "_blank";
      foot.rel = "noopener noreferrer";
    }

    var msgBar = null;
    var msgForm = null;
    if (profile.messages) {
      msgBar = el("button", "cm-leave", "Leave a message for the business");
      msgBar.type = "button";
      msgBar.addEventListener("click", function () { showMessageForm(true); });
      msgForm = buildMessageForm();
    }

    panel.appendChild(head);
    panel.appendChild(log);
    if (msgForm) panel.appendChild(msgForm);
    panel.appendChild(form);
    if (msgBar) panel.appendChild(msgBar);
    if (foot) panel.appendChild(foot);
    wrap.appendChild(panel);

    var launcher = null;
    if (!pageMode) {
      launcher = el("button", "cm-launcher");
      launcher.type = "button";
      launcher.setAttribute("aria-label", "Chat with " + profile.name + " (AI assistant)");
      launcher.innerHTML = '<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" ' +
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 5h16v11H9l-5 4z"/></svg>';
      launcher.addEventListener("click", function () { toggle(panel.hidden); });
      wrap.appendChild(launcher);
    }

    // A friendly hello. Once per visit (browser session), a few seconds after the page loads, the assistant
    // says hi in a small card above the bubble. It says it's an AI assistant, never opens the chat by itself,
    // and goes away for the rest of the visit when closed or used. Owners can turn it off with data-greet="off".
    // A greeting test: each visit is shown greeting A or B at random and keeps that one for the whole visit.
    // The owner sees which one gets more people chatting (and asking for work) on the Performance page.
    if (!pageMode && profile.greeting_b) {
      var chosen = null;
      try { chosen = window.sessionStorage.getItem("cm-variant:" + key); } catch (_) { /* ignore */ }
      if (chosen !== "a" && chosen !== "b") {
        chosen = Math.random() < 0.5 ? "a" : "b";
        try { window.sessionStorage.setItem("cm-variant:" + key, chosen); } catch (_) { /* ignore */ }
      }
      variant = chosen;
    }
    var hello = variant === "b" && profile.greeting_b ? profile.greeting_b : profile.greeting;
    var teaser = null;
    function dismissTeaser() { if (teaser) { teaser.remove(); teaser = null; } }
    function greetOnce() {
      var seen = "cm-greeted:" + key;
      try { if (window.sessionStorage.getItem(seen)) return; } catch (_) { /* storage blocked: still greet once */ }
      setTimeout(function () {
        if (!panel.hidden || teaser || !hello) return;
        try { window.sessionStorage.setItem(seen, "1"); } catch (_) { /* ignore */ }
        teaser = el("div", "cm-teaser");
        teaser.setAttribute("role", "region");
        teaser.setAttribute("aria-label", "Greeting from " + profile.name);
        var open = el("button", "cm-teaser-open");
        open.type = "button";
        open.appendChild(el("small", "cm-who", profile.name + " · AI assistant"));
        open.appendChild(el("span", null, hello));
        open.addEventListener("click", function () { dismissTeaser(); toggle(true); });
        var close = el("button", "cm-teaser-x", "\u00d7");
        close.type = "button";
        close.setAttribute("aria-label", "Dismiss greeting");
        close.addEventListener("click", dismissTeaser);
        teaser.appendChild(open);
        teaser.appendChild(close);
        wrap.insertBefore(teaser, launcher);
        if (variant) post("/api/public/greeting-shown", { key: key, variant: variant }).catch(function () {});
      }, 3000);
    }
    if (launcher && script.getAttribute("data-greet") !== "off" && profile.status !== "paused") greetOnce();
    root.appendChild(wrap);

    function field(label, control) {
      var wrapLabel = el("label", "cm-field");
      wrapLabel.appendChild(el("span", null, label));
      wrapLabel.appendChild(control);
      return wrapLabel;
    }

    // ---------------------------------------------------------------- leave a message
    function buildMessageForm() {
      var box = el("form", "cm-leave-form");
      box.hidden = true;
      var name = el("input"); name.maxLength = 80; name.autocomplete = "name"; name.required = true;
      var contact = el("input"); contact.maxLength = 120; contact.autocomplete = "email"; contact.required = true;
      contact.placeholder = "Email or phone number";
      var note = el("textarea"); note.maxLength = 1000; note.rows = 3; note.required = true;
      var status = el("p", "cm-leave-status");
      status.setAttribute("aria-live", "polite");
      var actions = el("div", "cm-leave-actions");
      var cancel = el("button", "cm-ghost", "Back to chat"); cancel.type = "button";
      var submit = el("button", "cm-send", "Send message"); submit.type = "submit";
      actions.appendChild(cancel);
      actions.appendChild(submit);
      box.appendChild(el("p", "cm-leave-title", "Leave your details and the business will get back to you."));
      box.appendChild(field("Your name", name));
      box.appendChild(field("How to reach you", contact));
      box.appendChild(field("Your message", note));
      box.appendChild(el("p", "cm-consent-note", profile.consent_notice ||
        "Your details are shared only with the business so they can reply."));
      box.appendChild(status);
      box.appendChild(actions);
      cancel.addEventListener("click", function () { showMessageForm(false); });
      box.addEventListener("submit", function (e) {
        e.preventDefault();
        if (busy) return;
        busy = true;
        submit.disabled = true;
        status.textContent = "Sending…";
        post("/api/public/message", {
          key: key, name: name.value.trim(), contact: contact.value.trim(), message: note.value.trim(),
          conversation_id: convo.id, visitor_token: convo.token,
        }).then(function (res) {
          if (res.ok) {
            name.value = ""; contact.value = ""; note.value = "";
            status.textContent = "";
            convo.contactSaved = true;
            showMessageForm(false);
            bubble("note", res.data.message || "Thanks! Your message was sent.");
          } else {
            status.textContent = res.data.error || "Couldn't send that. Please try again.";
          }
        }).catch(function () {
          status.textContent = "Couldn't reach the business. Check your connection and try again.";
        }).then(function () {
          busy = false;
          submit.disabled = false;
        });
      });
      box.prefill = function () {
        var lastAsk = null;
        for (var i = history.length - 1; i >= 0; i--) { if (history[i].role === "user") { lastAsk = history[i].content; break; } }
        if (lastAsk && !note.value) note.value = lastAsk;
        name.focus();
      };
      return box;
    }

    function showMessageForm(open) {
      if (!msgForm) return;
      msgForm.hidden = !open;
      log.hidden = open;
      form.hidden = open;
      msgBar.hidden = open;
      if (open) msgForm.prefill(); else input.focus();
    }

    // ---------------------------------------------------------------- handoff: contact with consent
    function offerContactForm() {
      if (convo.contactSaved || log.querySelector(".cm-contact")) return;
      var box = el("form", "cm-contact");
      box.appendChild(el("p", "cm-contact-title", "Want the team to reach you if you leave this page?"));
      var contact = el("input");
      contact.maxLength = 120;
      contact.placeholder = "Email or phone number";
      contact.setAttribute("aria-label", "Email or phone number");
      contact.autocomplete = "email";
      var consentLabel = el("label", "cm-consent");
      var consent = el("input");
      consent.type = "checkbox";
      consentLabel.appendChild(consent);
      consentLabel.appendChild(el("span", null, profile.consent_notice ||
        "Share this with the business so a person can reply about this conversation."));
      var save = el("button", "cm-send", "Share");
      save.type = "submit";
      var status = el("p", "cm-leave-status");
      box.appendChild(contact);
      box.appendChild(consentLabel);
      box.appendChild(save);
      box.appendChild(status);
      box.addEventListener("submit", function (e) {
        e.preventDefault();
        if (!consent.checked) { status.textContent = "Please tick the box to agree first."; return; }
        save.disabled = true;
        post("/api/public/contact", {
          key: key, conversation_id: convo.id, visitor_token: convo.token, contact: contact.value.trim(), consent: true,
        }).then(function (res) {
          if (res.ok) {
            convo.contactSaved = true;
            box.remove();
            bubble("note", res.data.message || "Thanks. The team can reach you there.");
            addRemoveLink();
          } else {
            status.textContent = res.data.error || "Couldn't save that. Please try again.";
            save.disabled = false;
          }
        }).catch(function () { status.textContent = "Couldn't reach the business."; save.disabled = false; });
      });
      log.appendChild(box);
      log.scrollTop = log.scrollHeight;
    }

    function addRemoveLink() {
      var remove = el("button", "cm-offer", "Remove my contact details");
      remove.type = "button";
      remove.addEventListener("click", function () {
        post("/api/public/contact", { key: key, conversation_id: convo.id, visitor_token: convo.token, contact: "" })
          .then(function (res) {
            if (res.ok) { convo.contactSaved = false; remove.remove(); bubble("note", res.data.message); }
          });
      });
      log.appendChild(remove);
    }

    function handoffStarted(data) {
      convo.withTeam = true;
      personBtn.disabled = true;
      personBtn.textContent = "Team notified";
      if (data.ask_contact) offerContactForm();
      startPolling();
    }

    function askForPerson() {
      if (convo.withTeam) return;
      personBtn.disabled = true;
      post("/api/public/handoff", { key: key, conversation_id: convo.id, visitor_token: convo.token })
        .then(function (res) {
          if (res.ok) {
            remember(res.data);
            bubble("bot", res.data.reply);
            handoffStarted(res.data);
          } else {
            personBtn.disabled = false;
            bubble("note", res.data.error || "Couldn't reach the team. Please try again.");
          }
        }).catch(function () {
          personBtn.disabled = false;
          bubble("note", "Couldn't reach the team. Check your connection and try again.");
        });
    }

    // Show team replies (and approved drafts) while a person has the conversation.
    function startPolling() {
      if (convo.polling || !convo.id || !convo.token) return;
      var tries = 0;
      convo.polling = setInterval(function () {
        if (document.hidden) return;   // a background tab waits
        if (++tries > 225) { clearInterval(convo.polling); convo.polling = null; return; }   // stop after ~30 min of open tab
        var url = API + "/api/public/conversation?key=" + encodeURIComponent(key) +
          "&conversation_id=" + encodeURIComponent(convo.id) + "&visitor_token=" + encodeURIComponent(convo.token) +
          "&after=" + convo.lastSeen;
        fetch(url).then(function (r) { return r.ok ? r.json() : null; }).then(function (data) {
          if (!data) return;
          (data.messages || []).forEach(function (m) {
            convo.lastSeen = Math.max(convo.lastSeen, m.id);
            if (m.sender === "human") {
              bubble("human", m.content, "Team member");
              history.push({ role: "assistant", content: m.content.slice(0, 1000) });
            }
          });
          if (data.status === "resolved") { clearInterval(convo.polling); convo.polling = null; }
        }).catch(function () {});
      }, 8000);
    }

    function bubble(who, text, label) {
      var b = el("div", "cm-msg " + who);
      if (label) b.appendChild(el("small", "cm-who", label));
      b.appendChild(document.createTextNode(text));
      log.appendChild(b);
      log.scrollTop = log.scrollHeight;
      return b;
    }

    function toggle(open) {
      if (open) dismissTeaser();
      panel.hidden = !open;
      if (launcher) launcher.setAttribute("aria-expanded", open ? "true" : "false");
      if (open) input.focus();
    }

    bubble("note", (profile.disclosure || "You're chatting with an AI assistant.") +
      (profile.human_hours ? " People on the team reply during business hours (" + profile.human_hours + ")." : ""));
    bubble("bot", hello);
    if (profile.status === "paused") bubble("note", "This assistant is taking a break right now. Please contact the business directly.");

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var text = input.value.trim();
      if (!text || busy) return;
      input.value = "";
      history.push({ role: "user", content: text.slice(0, 1000) });
      bubble("you", text);
      busy = true;
      send.disabled = true;
      var typing = convo.withTeam ? null : bubble("bot typing", "…");
      post("/api/public/chat", {
        key: key, messages: history.slice(-12), conversation_id: convo.id, visitor_token: convo.token,
      }).then(function (res) {
        if (typing) typing.remove();
        remember(res.data);
        if (res.ok && res.data.reply) {
          history.push({ role: "assistant", content: res.data.reply.slice(0, 1000) });
          bubble("bot", res.data.reply);
          if (res.data.handoff_note) bubble("bot", res.data.handoff_note);
          if (res.data.handoff) handoffStarted(res.data);
          if (res.data.offer_message && msgForm) {
            var offer = el("button", "cm-offer", "Leave a message for the business");
            offer.type = "button";
            offer.addEventListener("click", function () { showMessageForm(true); });
            log.appendChild(offer);
            log.scrollTop = log.scrollHeight;
          }
        } else {
          history.pop();  // let them try again
          if (res.data.handoff_note) {
            bubble("bot", res.data.handoff_note);
            handoffStarted(res.data);
          } else if (res.status === 402 || res.data.status) {
            bubble("note", "The assistant can't answer right now. Please contact the business directly.");
          } else {
            bubble("note", res.data.error || "Something went wrong. Please try again.");
          }
        }
      }).catch(function () {
        if (typing) typing.remove();
        history.pop();
        bubble("note", "Couldn't reach the assistant. Check your connection and try again.");
      }).then(function () {
        busy = false;
        send.disabled = false;
      });
    });

    root.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !pageMode) { toggle(false); if (launcher) launcher.focus(); }
    });
  }

  // ------------------------------------------------------------------ automatic styling
  // Match the bubble to the site it's on: the site's main brand color (from its buttons, header, and
  // links), how rounded its buttons are, its font, and whether the page is light or dark. Runs once in
  // the visitor's browser; nothing about the page is sent anywhere. A data-color="#hex" on the script
  // tag still wins for the color. Falls back to the assistant's own color when nothing stands out.
  function rgb(text) {
    var m = /rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:\s*[,/]\s*([\d.]+%?))?/.exec(text || "");
    if (!m) return null;
    var a = m[4] == null ? 1 : m[4].slice(-1) === "%" ? parseFloat(m[4]) / 100 : parseFloat(m[4]);
    return { r: +m[1], g: +m[2], b: +m[3], a: a };
  }

  function hsl(c) {
    var r = c.r / 255, g = c.g / 255, b = c.b / 255;
    var max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2, d = max - min;
    return { s: d === 0 ? 0 : d / (1 - Math.abs(2 * l - 1)), l: l };
  }

  function luminance(c) {
    function ch(v) { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }
    return 0.2126 * ch(c.r) + 0.7152 * ch(c.g) + 0.0722 * ch(c.b);
  }

  function hex(c) {
    return "#" + [c.r, c.g, c.b].map(function (v) { return ("0" + Math.round(v).toString(16)).slice(-2); }).join("");
  }

  function visible(node) {
    var box = node.getBoundingClientRect();
    return box.width > 0 && box.height > 0;
  }

  function pageBackground() {
    var nodes = [document.body, document.documentElement];
    for (var i = 0; i < nodes.length; i++) {
      var c = nodes[i] && rgb(getComputedStyle(nodes[i]).backgroundColor);
      if (c && c.a > 0.5) return c;
    }
    return { r: 255, g: 255, b: 255, a: 1 };
  }

  function siteStyle() {
    try {
      var votes = {};
      var best = null;
      function vote(text, weight) {
        var c = rgb(text);
        if (!c || c.a < 0.6) return;
        var h = hsl(c);
        if (h.s < 0.25 || h.l < 0.12 || h.l > 0.88) return;     // greys, black, and white aren't brand colors
        var k = [c.r >> 4, c.g >> 4, c.b >> 4].join(",");
        votes[k] = votes[k] || { c: c, w: 0 };
        votes[k].w += weight;
        if (!best || votes[k].w > best.w) best = votes[k];
      }
      var buttons = Array.prototype.slice.call(document.querySelectorAll(
        "button, input[type=submit], [role=button], a[class*=button], a[class*=btn], .button, .btn, [class*=cta]"), 0, 80)
        .filter(visible);
      var radii = [];
      buttons.forEach(function (b) {
        var cs = getComputedStyle(b);
        vote(cs.backgroundColor, 3);
        var height = b.getBoundingClientRect().height;
        var r = parseFloat(cs.borderTopLeftRadius) || 0;
        if (rgb(cs.backgroundColor) && rgb(cs.backgroundColor).a > 0.5 && height) radii.push(r / height);
      });
      Array.prototype.slice.call(document.querySelectorAll("header, nav, [role=banner]"), 0, 6).forEach(function (n) {
        vote(getComputedStyle(n).backgroundColor, 2);
      });
      Array.prototype.slice.call(document.querySelectorAll("a[href]"), 0, 60).filter(visible).forEach(function (a) {
        vote(getComputedStyle(a).color, 1);
      });

      var accent = null;
      if (best) {
        var c = { r: best.c.r, g: best.c.g, b: best.c.b };
        // White text sits on the accent, so darken until it's readable (WCAG 4.5:1).
        for (var i = 0; i < 12 && (1.05) / (luminance(c) + 0.05) < 4.5; i++) {
          c = { r: c.r * 0.88, g: c.g * 0.88, b: c.b * 0.88 };
        }
        accent = hex(c);
      }

      var shape = null;
      if (radii.length) {
        radii.sort(function (x, y) { return x - y; });
        var mid = radii[Math.floor(radii.length / 2)];
        shape = mid >= 0.4 ? "round" : mid < 0.08 ? "square" : "soft";
      }

      var font = (getComputedStyle(document.body).fontFamily || "").trim();
      if (/^(monospace|serif|sans-serif|system-ui)$/i.test(font) || font.length > 300) font = "";

      return { accent: accent, shape: shape, font: font, dark: luminance(pageBackground()) < 0.2 };
    } catch (e) {
      return null;     // never let styling break the chat
    }
  }

  // The owner can limit the bubble to some pages (e.g. /checkout). The server sends that list for this
  // site; null means every page. A path covers itself and the pages under it.
  function onListedPage(pages) {
    if (!pages) return true;
    var here = location.pathname.toLowerCase().replace(/\/+$/, "");
    for (var i = 0; i < pages.length; i++) {
      if (here === pages[i] || here.indexOf(pages[i] + "/") === 0) return true;
    }
    return false;
  }

  function followPages(host, pages) {
    if (!pages) return;
    var last = null;
    function check() {
      if (location.pathname === last) return;
      last = location.pathname;
      host.style.display = onListedPage(pages) ? "" : "none";
    }
    check();
    // Sites that change pages without reloading (Wix, Squarespace, Shopify themes) only change the URL.
    window.addEventListener("popstate", check);
    setInterval(check, 1000);
  }

  if (pageMode) {
    mount({
      name: script.getAttribute("data-name") || "AI assistant",
      greeting: script.getAttribute("data-greeting") || "Hi! How can I help?",
      color: script.getAttribute("data-color"),
      status: script.getAttribute("data-status"),
      messages: script.getAttribute("data-messages") === "on",
      disclosure: script.getAttribute("data-disclosure"),
      human_hours: script.getAttribute("data-hours"),
      consent_notice: script.getAttribute("data-consent"),
      hide_branding: script.getAttribute("data-hide-branding") === "on",
    });
    return;
  }
  fetch(API + "/api/public/assistant?key=" + encodeURIComponent(key))
    .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
    .then(function (profile) {
      if (document.body) mount(profile);
      else document.addEventListener("DOMContentLoaded", function () { mount(profile); });
    })
    .catch(function (status) {
      console.warn("Circuit11 AI: assistant not available on this website (" + status + "). " +
        "Check the key and the allowed websites in your shelf.");
    });
})();
