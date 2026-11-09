/* CortexMods chat bubble. Businesses paste one line into their website:
 *
 *   <script src="https://YOUR-HOST/static/widget.js" data-cortexmods-key="pk_..." async></script>
 *
 * Bubble mode (default): a chat button in the bottom-right corner opens a chat panel.
 * Page mode (data-mode="page"): fills #cm-root on the hosted chat page.
 *
 * Safety: renders inside a shadow root (no clashes with the host site's CSS), all text is set
 * with textContent (never HTML), and the conversation lives only in memory.
 */
(function () {
  "use strict";
  var script = document.currentScript;
  if (!script) return;
  var key = script.getAttribute("data-cortexmods-key");
  var pageMode = script.getAttribute("data-mode") === "page";
  if (!key) { console.warn("CortexMods: missing data-cortexmods-key"); return; }
  var API = new URL(script.src, location.href).origin;
  var history = [];
  var busy = false;

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function mount(profile) {
    var host = pageMode ? document.getElementById("cm-root") : document.createElement("div");
    if (!host) return;
    if (!pageMode) {
      host.setAttribute("data-cortexmods", "");
      document.body.appendChild(host);
    }
    var root = host.attachShadow({ mode: "open" });
    host.style.setProperty("--cm-accent", profile.color || "#2F6FED");

    var css = el("link");
    css.rel = "stylesheet";
    css.href = API + "/static/widget.css";
    root.appendChild(css);

    var wrap = el("div", pageMode ? "cm page" : "cm");
    var panel = el("section", "cm-panel");
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", "Chat with " + profile.name);
    if (!pageMode) panel.hidden = true;

    var head = el("header", "cm-head");
    var dot = el("span", "cm-dot");
    dot.setAttribute("aria-hidden", "true");
    var titles = el("div", "cm-titles");
    titles.appendChild(el("b", null, profile.name));
    titles.appendChild(el("span", null, "AI assistant"));
    head.appendChild(dot);
    head.appendChild(titles);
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

    var foot = el("a", "cm-foot", "AI assistant by CortexMods");
    foot.href = API + "/";
    foot.target = "_blank";
    foot.rel = "noopener";

    // "Leave a message": the customer's name and contact details go to the business by email.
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
    panel.appendChild(foot);
    wrap.appendChild(panel);

    var launcher = null;
    if (!pageMode) {
      launcher = el("button", "cm-launcher");
      launcher.type = "button";
      launcher.setAttribute("aria-label", "Chat with " + profile.name);
      launcher.innerHTML = '<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" ' +
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 5h16v11H9l-5 4z"/></svg>';
      launcher.addEventListener("click", function () { toggle(panel.hidden); });
      wrap.appendChild(launcher);
    }
    root.appendChild(wrap);

    function field(label, input) {
      var wrapLabel = el("label", "cm-field");
      wrapLabel.appendChild(el("span", null, label));
      wrapLabel.appendChild(input);
      return wrapLabel;
    }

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
      box.appendChild(status);
      box.appendChild(actions);
      cancel.addEventListener("click", function () { showMessageForm(false); });
      box.addEventListener("submit", function (e) {
        e.preventDefault();
        if (busy) return;
        busy = true;
        submit.disabled = true;
        status.textContent = "Sending…";
        fetch(API + "/api/public/message", {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ key: key, name: name.value.trim(), contact: contact.value.trim(), message: note.value.trim() }),
        }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (data) { return { ok: r.ok, data: data }; });
        }).then(function (res) {
          if (res.ok) {
            name.value = ""; contact.value = ""; note.value = "";
            status.textContent = "";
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

    function bubble(who, text) {
      var b = el("div", "cm-msg " + who, text);
      log.appendChild(b);
      log.scrollTop = log.scrollHeight;
      return b;
    }

    function toggle(open) {
      panel.hidden = !open;
      if (launcher) launcher.setAttribute("aria-expanded", open ? "true" : "false");
      if (open) input.focus();
    }

    bubble("bot", profile.greeting);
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
      var typing = bubble("bot typing", "…");
      fetch(API + "/api/public/chat", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ key: key, messages: history.slice(-12) }),
      }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (data) { return { ok: r.ok, data: data }; });
      }).then(function (res) {
        typing.remove();
        if (res.ok && res.data.reply) {
          history.push({ role: "assistant", content: res.data.reply.slice(0, 1000) });
          bubble("bot", res.data.reply);
          if (res.data.offer_message && msgForm) {
            var offer = el("button", "cm-offer", "Leave a message for the business");
            offer.type = "button";
            offer.addEventListener("click", function () { showMessageForm(true); });
            log.appendChild(offer);
            log.scrollTop = log.scrollHeight;
          }
        } else {
          history.pop();  // let them try again
          bubble("note", res.data.error || "Something went wrong. Please try again.");
        }
      }).catch(function () {
        typing.remove();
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

  if (pageMode) {
    mount({
      name: script.getAttribute("data-name") || "AI assistant",
      greeting: script.getAttribute("data-greeting") || "Hi! How can I help?",
      color: script.getAttribute("data-color"),
      status: script.getAttribute("data-status"),
      messages: script.getAttribute("data-messages") === "on",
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
      console.warn("CortexMods: assistant not available on this website (" + status + "). " +
        "Check the key and the allowed websites in your shelf.");
    });
})();
