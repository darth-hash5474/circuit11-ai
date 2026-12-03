/* Circuit11 AI Team console. Plain JS, no build step. All text goes in with textContent (never HTML). */
(function () {
  "use strict";

  // ------------------------------------------------------------------ tiny helpers
  var main = document.getElementById("c-main");
  var nav = document.getElementById("c-nav");
  var banner = document.getElementById("c-banner");
  var toastEl = document.getElementById("c-toast");
  var me = null;
  var timers = [];
  var routeVersion = 0;

  function h(tag, attrs) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v == null || v === false) return;
        if (k === "class") node.className = v;
        else if (k === "text") node.textContent = v;
        else if (k.slice(0, 2) === "on") node.addEventListener(k.slice(2), v);
        else if (k === "checked" || k === "disabled" || k === "selected" || k === "hidden") node[k] = !!v;
        else if (k === "value") node.value = v;
        else node.setAttribute(k, v === true ? "" : String(v));
      });
    }
    for (var i = 2; i < arguments.length; i++) add(node, arguments[i]);
    return node;
  }
  function add(node, child) {
    if (child == null || child === false) return;
    if (Array.isArray(child)) { child.forEach(function (c) { add(node, c); }); return; }
    node.appendChild(typeof child === "string" || typeof child === "number" ? document.createTextNode(String(child)) : child);
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function render() { clear(main); for (var i = 0; i < arguments.length; i++) add(main, arguments[i]); }

  function toast(msg, isError) {
    toastEl.textContent = msg;
    toastEl.className = "c-toast" + (isError ? " err" : "");
    toastEl.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { toastEl.hidden = true; }, isError ? 6000 : 2800);
  }

  function api(path, options) {
    options = options || {};
    var method = options.method || "GET";
    var init = { method: method, headers: {}, credentials: "same-origin" };
    if (method !== "GET") {
      init.headers["x-deskflyai"] = "1";
      init.headers["content-type"] = "application/json";
      init.body = JSON.stringify(options.body || {});
    }
    return fetch(path, init).then(function (r) {
      if (r.status === 401) { window.location.href = "/app#/login"; return Promise.reject(new Error("Please log in.")); }
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) {
          var detail = data.detail;
          if (Array.isArray(detail)) detail = detail.map(function (d) { return d.msg; }).join("; ");
          throw new Error(detail || data.error || ("Something went wrong (" + r.status + ")."));
        }
        return data;
      });
    });
  }
  function act(promise, okMessage) {
    return promise.then(function (data) { if (okMessage) toast(okMessage); return data; })
      .catch(function (err) { toast(err.message, true); throw err; });
  }
  function when(ts) {
    if (!ts) return "";
    var d = new Date(ts * 1000);
    return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  }
  function pill(text, cls) { return h("span", { class: "pill " + (cls || text || ""), text: label(text) }); }
  var LABELS = {
    active: "AI handling", needs_human: "Needs a person", human_active: "Person replying", resolved: "Resolved",
    held_for_review: "Waiting for approval", held: "Held", approved: "Approved", edited: "Edited", rejected: "Rejected",
    web_chat: "Website chat", offline: "Left a message", email: "Email", sms: "Text",
    custom_request: "Job request", emergency: "Emergency", support: "Support", new: "New", contacted: "Contacted", quoted: "Quoted", won: "Won", lost: "Lost",
    low_confidence: "AI unsure", restricted_topic: "Restricted topic", customer_request: "Asked for a person",
    policy_rule: "Rule matched", error: "AI unavailable", passed: "Passed", failed: "Failed", running: "Running",
    client_owner: "Owner", client_reviewer: "Reviewer", operator: "Operator",
    escalate: "Hand off to a person", hold_for_approval: "Hold for approval",
    auto: "Send automatically", approve_first: "Approve first", answer: "Answer", refuse: "Decline",
    pricing: "Pricing", refunds: "Refunds", legal: "Legal", medical: "Medical", commitments: "Promises", custom: "Custom"
  };
  function label(v) { return LABELS[v] || (v == null ? "" : String(v).replace(/_/g, " ")); }
  function stopTimers() { timers.forEach(clearInterval); timers = []; }
  function go(hash) { if (window.location.hash === hash) route(); else window.location.hash = hash; }
  function field(text, input, hint) { return h("label", { class: "f" }, h("span", { text: text }), input, hint ? h("small", { text: hint }) : null); }
  function card(title) {
    var node = h("section", { class: "card" }, title ? h("h2", { text: title }) : null);
    for (var i = 1; i < arguments.length; i++) add(node, arguments[i]);
    return node;
  }
  function canManage(ov) { return ov.roles.indexOf("client_owner") >= 0 || ov.roles.indexOf("operator") >= 0; }

  // ------------------------------------------------------------------ chrome
  function setNav(wid, ov, current) {
    clear(nav);
    var items = [];
    if (wid) {
      items.push(["Inbox", "#/w/" + wid, "inbox", ov ? ov.counts.open : 0]);
      items.push(["Tickets", "#/w/" + wid + "/tickets", "tickets", ov ? ov.counts.tickets_overdue : 0]);
      items.push(["Performance", "#/w/" + wid + "/performance", "performance", 0]);
      items.push(["Approvals", "#/w/" + wid + "/held", "held", ov ? ov.counts.held : 0]);
      items.push(["Corrections", "#/w/" + wid + "/corrections", "corrections", ov ? ov.counts.proposed_corrections : 0]);
      if (ov && canManage(ov)) {
        items.push(["Settings", "#/w/" + wid + "/settings", "settings", 0]);
        items.push(["Billing", "#/w/" + wid + "/billing", "billing", 0]);
        items.push(["Data", "#/w/" + wid + "/data", "data", 0]);
      }
    }
    if (me && me.workspaces.length > 1) items.push(["Workspaces", "#/", "picker", 0]);
    if (me && me.is_operator) items.push(["Operator", "#/operator", "operator", 0]);
    if (me && me.is_operator && !me.operator_locked) items.push(["Vault agents", "#/operator/agents", "vault", 0]);
    items.forEach(function (it) {
      add(nav, h("a", { href: it[1], class: it[2] === current ? "on" : null }, it[0],
        it[3] ? h("span", { class: "count", text: String(it[3]) }) : null));
    });
    if (ov && ov.operating_as_operator) {
      banner.textContent = "Operating as the platform operator in " + ov.workspace.name +
        ". Changes you make here are recorded in this client's audit log.";
      banner.hidden = false;
    } else if (me && me.billing_exempt) {
      banner.textContent = "Vault login active: agent runs you start aren't billed, and are recorded as exempt usage. " +
        "This ends when your authenticator unlock expires, you log out, or you log in again.";
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  function overview(wid) { return api("/api/workspaces/" + wid + "/overview"); }

  // ------------------------------------------------------------------ router
  function route() {
    stopTimers();
    var version = ++routeVersion;
    var raw = (window.location.hash || "#/").slice(1);
    var q = raw.indexOf("?");
    var query = new URLSearchParams(q >= 0 ? raw.slice(q + 1) : "");
    var parts = (q >= 0 ? raw.slice(0, q) : raw).split("/").filter(Boolean);
    var ready = api("/api/console/me").then(function (data) {
      me = data;
      document.getElementById("c-email").textContent = data.user.email;
      return data;
    });
    ready.then(function () {
      if (version !== routeVersion) return;
      if (parts[0] === "operator" && parts[1] === "agents") return viewVaultAgents();
      if (parts[0] === "operator") return viewOperator();
      if (parts[0] !== "w" || !parts[1]) return viewPicker();
      var wid = parseInt(parts[1], 10);
      return overview(wid).then(function (ov) {
        if (version !== routeVersion) return;
        var section = parts[2] || "inbox";
        setNav(wid, ov, section === "c" ? "inbox" : section === "a" ? "inbox" : section);
        if (section === "c" && parts[3]) return viewConversation(wid, ov, decodeURIComponent(parts[3]));
        if (section === "a" && parts[3]) return viewAgent(wid, ov, decodeURIComponent(parts[3]));
        if (section === "tickets") return viewTickets(wid, ov, version);
        if (section === "performance") return viewPerformance(wid, ov, version);
        if (section === "held") return viewHeld(wid, ov);
        if (section === "corrections") return viewCorrections(wid, ov);
        if (section === "settings") return viewSettings(wid, ov);
        if (section === "billing") return viewBilling(wid, ov, query);
        if (section === "data") return viewData(wid, ov);
        return viewInbox(wid, ov, version);
      });
    }).catch(function (err) {
      if (version !== routeVersion) return;
      render(card("Couldn't open this page", h("p", { text: err.message }), h("a", { class: "c-btn", href: "#/", text: "Back to start" })));
    });
  }

  // ------------------------------------------------------------------ workspace picker
  function viewPicker() {
    setNav(null, null, "picker");
    var list = me.workspaces;
    if (list.length === 1 && !me.is_operator) { window.location.replace("#/w/" + list[0].id); return; }
    render(
      h("h1", { text: "Your workspaces" }),
      h("p", { class: "lead", text: "Pick a business to see its conversations, approvals, and assistant settings." }),
      card(null, h("ul", { class: "list" }, list.map(function (w) {
        return h("li", null, h("a", { class: "conv", href: "#/w/" + w.id },
          h("div", { class: "row between" }, h("b", { text: w.name }),
            h("span", { class: "row" }, w.roles.map(function (r) { return pill(r, "role"); }),
              w.managed_by_operator ? pill("managed", "role") : null))));
      })))
    );
  }

  // ------------------------------------------------------------------ inbox
  var inboxFilter = { status: "open", escalated: false, rating: "" };

  function viewInbox(wid, ov, version) {
    var listBox = h("div");
    var agents = card("Assistants", ov.agents.length ? h("ul", { class: "list" }, ov.agents.map(function (a) {
      return h("li", null, h("a", { class: "conv", href: "#/w/" + wid + "/a/" + encodeURIComponent(a.id) },
        h("div", { class: "row between" }, h("b", { text: a.name }),
          h("span", { class: "row" },
            pill(a.published ? (a.published.status === "live" ? "On your website" : "Paused") : "Not live", a.published && a.published.status === "live" ? "active" : ""),
            a.eval ? pill("Evals " + Math.round((a.eval.pass_rate || 0) * 100) + "%", a.eval.status) : pill("No evals yet", ""),
            ov.workspace.managed_by_operator ? pill(a.checklist_ready ? "Checklist done" : "Checklist open", a.checklist_ready ? "done" : "held") : null)),
        h("div", { class: "preview", text: "Replies: " + label(a.delivery_mode) + " for email follow-ups. Open for rules, evals, and go-live." })));
    })) : h("p", { class: "c-muted" }, "No assistants yet. ", h("a", { href: "/app#/shelf", text: "Build one on your shelf." })));

    function filterButton(text, on, fn) { return h("button", { class: "c-btn small" + (on ? " on" : ""), type: "button", text: text, onclick: fn }); }
    function filters() {
      var statuses = [["open", "Needs attention"], ["needs_human", "Needs a person"], ["human_active", "Person replying"],
        ["held_for_review", "Waiting for approval"], ["resolved", "Resolved"], ["", "All"]];
      return h("div", { class: "filters" },
        statuses.map(function (s) { return filterButton(s[1], inboxFilter.status === s[0], function () { inboxFilter.status = s[0]; load(); }); }),
        filterButton("Escalated only", inboxFilter.escalated, function () { inboxFilter.escalated = !inboxFilter.escalated; load(); }),
        filterButton("Rated bad", inboxFilter.rating === "bad", function () { inboxFilter.rating = inboxFilter.rating === "bad" ? "" : "bad"; load(); }));
    }
    var filterBox = h("div");

    function load() {
      clear(filterBox); add(filterBox, filters());
      var qs = new URLSearchParams();
      if (inboxFilter.status) qs.set("status", inboxFilter.status);
      if (inboxFilter.escalated) qs.set("escalated", "true");
      if (inboxFilter.rating) qs.set("rating", inboxFilter.rating);
      api("/api/workspaces/" + wid + "/conversations?" + qs.toString()).then(function (data) {
        if (version !== routeVersion) return;
        clear(listBox);
        if (!data.conversations.length) {
          add(listBox, h("p", { class: "c-muted", text: inboxFilter.status === "open"
            ? "Nothing needs you right now. When the assistant hands a customer to your team, it shows up here and we email you."
            : "No conversations match these filters." }));
          return;
        }
        add(listBox, h("ul", { class: "list" }, data.conversations.map(function (c) {
          return h("li", null, h("a", { class: "conv", href: "#/w/" + wid + "/c/" + encodeURIComponent(c.id) },
            h("div", { class: "row between" },
              h("span", { class: "row" }, h("b", { text: c.agent_name }), pill(c.status), pill(c.channel, "channel"),
                c.urgent ? pill("emergency", "bad") : null, c.reason ? pill(c.kind === "custom_request" ? "custom_request" : c.reason, "reason") : null, c.held ? pill(c.held + " held", "held") : null,
                c.has_contact ? pill("contact left", "") : null),
              h("span", { class: "c-muted small", text: when(c.updated_at) })),
            h("div", { class: "preview", text: c.preview ? "“" + c.preview + "”" : "(no customer text)" })));
        })));
      }).catch(function (err) { toast(err.message, true); });
    }

    var s = ov.counts;
    render(
      h("h1", { text: ov.workspace.name }),
      h("p", { class: "lead", text: "Conversations the AI handed to your team, replies waiting for approval, and fixes to make it smarter." }),
      h("div", { class: "stats" },
        h("a", { class: "stat", href: "#/w/" + wid }, h("b", { text: String(s.open) }), "need attention"),
        h("a", { class: "stat", href: "#/w/" + wid + "/held" }, h("b", { text: String(s.held) }), "replies to approve"),
        h("a", { class: "stat", href: "#/w/" + wid + "/corrections" }, h("b", { text: String(s.proposed_corrections) }), "suggested fixes"),
        ov.workspace.managed_by_operator ? h("div", { class: "stat" }, h("b", { text: String(ov.workspace.message_credits_remaining) }), "messages left") : null),
      card("Inbox", filterBox, listBox, h("p", { class: "c-muted small", text: "Refreshes every 20 seconds." })),
      agents
    );
    load();
    timers.push(setInterval(load, 20000));
  }

  // ------------------------------------------------------------------ conversation
  // ------------------------------------------------------------------ tickets
  // Every handoff is a ticket. Custom requests (someone asking for something built) are the ones worth money, so
  // this page is a small pipeline: stage, deal value, and a reply-by clock.
  var ticketFilter = "";
  var STAGES = ["new", "contacted", "quoted", "won", "lost"];
  function usd(n) { return "$" + Math.round(n || 0).toLocaleString(); }
  function dueText(t) {
    if (t.stage !== "new" || t.status === "resolved") return null;
    var mins = Math.round((t.due_at * 1000 - Date.now()) / 60000);
    if (mins < 0) return "Overdue by " + (-mins >= 120 ? Math.round(-mins / 60) + " h" : -mins + " min");
    return "Reply within " + (mins >= 120 ? Math.round(mins / 60) + " h" : mins + " min");
  }
  function viewTickets(wid, ov, version) {
    var box = h("div");
    var stats = h("div", { class: "stats" });
    function ticketCard(t) {
      var due = dueText(t);
      var stage = h("select", { "aria-label": "Stage for " + t.number }, STAGES.map(function (s) {
        var o = h("option", { value: s, text: label(s) }); if (s === t.stage) o.selected = true; return o;
      }));
      var value = h("input", { type: "number", min: "0", step: "50", placeholder: "Deal value $", "aria-label": "Deal value for " + t.number,
        value: t.value_usd == null ? "" : String(t.value_usd) });
      function save() {
        var body = { stage: stage.value };
        if (value.value === "") body.clear_value = true; else body.value_usd = parseFloat(value.value);
        act(api("/api/workspaces/" + wid + "/tickets/" + t.id, { method: "PATCH", body: body }), "Saved").then(load).catch(function () {});
      }
      stage.addEventListener("change", save);
      value.addEventListener("change", save);
      return h("li", { class: "ticket" + (t.overdue ? " overdue" : "") },
        h("div", { class: "row" }, h("b", { text: t.number }), t.urgent ? pill("emergency", "bad") : null, pill(t.kind, t.kind === "custom_request" ? "role" : null),
          pill(t.stage, "stage-" + t.stage), due ? h("span", { class: "due" + (t.overdue ? " late" : ""), text: due }) : null,
          h("span", { class: "c-muted small", text: t.agent_name + " · " + when(t.created_at) })),
        h("p", { class: "tsum", text: t.summary }),
        t.contact ? h("p", { class: "small" }, "Contact: ", h("b", { text: t.contact })) : h("p", { class: "c-muted small", text: "No contact details left yet." }),
        h("div", { class: "row tools" }, stage, value,
          h("a", { class: "c-btn small", href: "#/w/" + wid + "/c/" + encodeURIComponent(t.conversation_id), text: "Open chat and reply" })));
    }
    function load() {
      api("/api/workspaces/" + wid + "/tickets" + (ticketFilter ? "?stage=" + ticketFilter : "")).then(function (data) {
        if (version !== routeVersion) return;
        var s = data.summary;
        clear(stats);
        add(stats, [
          h("div", { class: "stat" }, h("b", { text: String(s.overdue) }), "overdue (past 24 h)"),
          h("div", { class: "stat" }, h("b", { text: usd(s.open_value_usd) }), "open pipeline"),
          h("div", { class: "stat" }, h("b", { text: usd(s.won_value_usd) }), "won"),
          h("div", { class: "stat" }, h("b", { text: String(s.stages.new.count) }), "new")]);
        clear(box);
        add(box, data.tickets.length ? h("ul", { class: "list" }, data.tickets.map(ticketCard))
          : h("p", { class: "c-muted", text: "No tickets yet. When a customer asks for a person or for something custom, it shows up here with a 24-hour reply clock." }));
      }).catch(function (err) { toast(err.message, true); });
    }
    var filters = h("div", { class: "row" }, [["", "All"]].concat(STAGES.map(function (s) { return [s, label(s)]; })).map(function (f) {
      return h("button", { class: "c-btn small" + (ticketFilter === f[0] ? " on" : ""), type: "button", text: f[1], onclick: function () { ticketFilter = f[0]; route(); } });
    }));
    render(h("h1", { text: "Tickets" }), stats, filters, box);
    load();
  }

  // ------------------------------------------------------------------ performance
  // Plain counts of what chats turned into. No scores: with a handful of chats a "winner" is mostly luck, so the
  // page shows the numbers and says how many it is based on.
  var perfDays = 30;
  function pct(n, d) { return d ? Math.round(100 * n / d) + "%" : "–"; }
  function viewPerformance(wid, ov, version) {
    var box = h("div");
    function table(rows, head) {
      return h("table", { class: "perf" },
        h("thead", null, h("tr", null, head.map(function (t) { return h("th", { text: t }); }))),
        h("tbody", null, rows.map(function (r) { return h("tr", null, r.map(function (c) { return h("td", { text: String(c) }); })); })));
    }
    function row(name, b) {
      return [name, b.chats, b.tickets, b.quoted == null ? "" : b.quoted, b.won, usd(b.won_value_usd),
        b.reply_due ? pct(b.replied_in_24h, b.reply_due) : "–"];
    }
    var HEAD = ["", "Chats", "Tickets", "Quoted", "Won", "Won value", "Replied in 24 h"];
    function agentBlock(a) {
      var parts = [h("h2", { text: a.name }), table([row("All", a.totals)].concat(
        Object.keys(a.versions).map(function (v) { return row("Version " + v, a.versions[v]); })), HEAD)];
      var vs = a.variants, names = Object.keys(vs).sort();
      if (a.greeting_b || names.length) {
        parts.push(h("h3", { text: "Greeting test" }));
        if (!names.length) parts.push(h("p", { class: "c-muted small", text: "Running. Numbers appear once visitors have seen the greeting." }));
        else parts.push(table(names.map(function (n) {
          var b = vs[n];
          return [n === "a" ? "A (current greeting)" : "B (alternative)", b.shown || 0, b.chats, pct(b.chats, b.shown), b.tickets, b.won];
        }), ["", "Greetings shown", "Chats started", "Chat rate", "Tickets", "Won"]));
        var small = names.some(function (n) { return (vs[n].shown || 0) < 100; });
        if (small) parts.push(h("p", { class: "c-muted small", text: "Fewer than 100 greetings per side so far. Small gaps at this size are mostly chance; let it run before choosing." }));
      }
      var field = h("textarea", { rows: "2", maxlength: "400", "aria-label": "Alternative greeting for " + a.name,
        placeholder: "Alternative greeting (B). Half of visitors see this instead of your current greeting.", text: a.greeting_b || "" });
      var save = h("button", { class: "c-btn small", type: "button", text: a.greeting_b ? "Update test" : "Start test", onclick: function () {
        act(api("/api/assistants/" + encodeURIComponent(a.id) + "/publication", { method: "PUT", body: { greeting_b: field.value.trim() } }), "Saved").then(load).catch(function () {});
      } });
      var stop = a.greeting_b ? h("button", { class: "c-btn small", type: "button", text: "End test", onclick: function () {
        act(api("/api/assistants/" + encodeURIComponent(a.id) + "/publication", { method: "PUT", body: { greeting_b: "" } }), "Test ended").then(load).catch(function () {});
      } }) : null;
      parts.push(h("div", { class: "row tools" }, field, save, stop));
      return h("section", { class: "perf-agent" }, parts);
    }
    function load() {
      api("/api/workspaces/" + wid + "/performance?days=" + perfDays).then(function (data) {
        if (version !== routeVersion) return;
        clear(box);
        add(box, data.agents.length ? data.agents.map(agentBlock)
          : h("p", { class: "c-muted", text: "No assistants yet." }));
      }).catch(function (err) { toast(err.message, true); });
    }
    var range = h("div", { class: "row" }, [7, 30, 90].map(function (d) {
      return h("button", { class: "c-btn small" + (perfDays === d ? " on" : ""), type: "button", text: "Last " + d + " days",
        onclick: function () { perfDays = d; route(); } });
    }));
    render(h("h1", { text: "Performance" }), range, box);
    load();
  }

  function viewConversation(wid, ov, cid) {
    api("/api/workspaces/" + wid + "/conversations/" + encodeURIComponent(cid)).then(function (c) {
      var who = { end_customer: "Customer", ai: "AI assistant", human: "Team member" };
      var msgs = h("div", { class: "msgs" }, c.messages.map(function (m) {
        var cls = "msg " + m.sender + (m.review_status === "held" ? " held" : "") + (m.review_status === "rejected" ? " rejected" : "");
        var head = who[m.sender] || m.sender;
        if (m.sender === "ai" && m.model_used === "system") head = "Automatic message";
        if (m.sender === "human" && m.reviewed_by_email) head += " (" + m.reviewed_by_email + ")";
        var tools = null;
        if (m.sender === "ai" && m.model_used !== "system" && m.review_status !== "held") tools = ratingTools(wid, m, cid);
        return h("div", { class: cls },
          h("div", { class: "who" }, head + " · " + when(m.created_at) + " ",
            m.review_status !== "none" ? pill(m.review_status) : null, m.rating ? pill("rated " + m.rating, m.rating === "bad" ? "bad" : "done") : null),
          h("div", { class: "body", text: m.content }),
          m.review_status === "held" ? h("div", { class: "tools" }, h("a", { href: "#/w/" + wid + "/held", text: "Review this draft in Approvals" })) : null,
          tools);
      }));

      var replyBox = h("textarea", { maxlength: "4000", placeholder: "Write your reply to the customer…" });
      var replyNote = h("p", { class: "c-muted small" });
      var replyForm = h("form", { class: "stack", onsubmit: function (e) {
        e.preventDefault();
        var text = replyBox.value.trim();
        if (!text) return;
        act(api("/api/workspaces/" + wid + "/conversations/" + encodeURIComponent(cid) + "/reply", { method: "POST", body: { text: text } }),
          "Reply sent").then(function (r) {
          replyBox.value = "";
          if (r.note) toast(r.note);
          route();
        });
      } }, replyBox, h("div", { class: "row" },
        h("button", { class: "c-btn primary", type: "submit", text: "Send reply" }),
        c.status !== "resolved" ? h("button", { class: "c-btn", type: "button", text: "Mark resolved", onclick: function () {
          act(api("/api/workspaces/" + wid + "/conversations/" + encodeURIComponent(cid) + "/resolve", { method: "POST" }), "Resolved").then(route);
        } }) : null), replyNote);
      replyNote.textContent = c.contact
        ? (c.contact.indexOf("@") >= 0 ? "Your reply is shown in the chat and emailed to " + c.contact + "."
          : "Your reply is shown in the chat if it's still open. They left a phone number, so call or text them for anything urgent.")
        : "Your reply shows in the customer's chat window if it's still open. They didn't leave contact details.";

      var side = h("div", null,
        card("About this conversation",
          h("p", null, pill(c.status), " ", pill(c.channel, "channel")),
          h("p", { class: "small" }, "Assistant: ", h("a", { href: "#/w/" + wid + "/a/" + encodeURIComponent(c.agent_id), text: c.agent_name })),
          h("p", { class: "small", text: "Started " + when(c.created_at) + (c.closed_at ? " · closed " + when(c.closed_at) : "") }),
          h("p", { class: "small", text: c.ai_disclosed_at ? "The customer was shown that this is an AI assistant." : "" }),
          c.contact ? h("p", { class: "small" }, "Contact: ", h("b", { text: c.contact }), " (consent given " + when(c.consent_at) + ")")
            : h("p", { class: "small c-muted", text: "No contact details left." }),
          canManage(ov) ? h("button", { class: "c-btn danger small", type: "button", text: "Delete this conversation", onclick: function () {
            if (!window.confirm("Delete this whole conversation permanently? This can't be undone.")) return;
            act(api("/api/workspaces/" + wid + "/conversations/" + encodeURIComponent(cid), { method: "DELETE" }), "Deleted").then(function () { go("#/w/" + wid); });
          } }) : null),
        c.escalations.length ? card("Why it was handed off", c.escalations.map(function (e) {
          return h("div", { class: "stack" }, h("p", null, e.urgent ? pill("emergency", "bad") : null, " ", pill(e.kind === "custom_request" ? "custom_request" : e.reason, "reason"), " ", pill(e.status), " ", h("span", { class: "c-muted small", text: when(e.created_at) })),
            h("div", { class: "summary", text: e.summary || "(no summary)" }));
        })) : null);

      render(
        h("p", null, h("a", { href: "#/w/" + wid, text: "← Back to inbox" })),
        h("h1", { text: "Conversation with a customer" }),
        h("div", { class: "grid" }, h("div", null, card("Transcript", msgs), card("Reply as a person", replyForm)), side)
      );
    });
  }

  function ratingTools(wid, m, cid) {
    var noteBox = h("textarea", { maxlength: "1000", placeholder: "What should it have said? (optional, but it lets us suggest a fix)" });
    var badForm = h("div", { class: "stack", hidden: true }, noteBox, h("div", { class: "row" },
      h("button", { class: "c-btn small primary", type: "button", text: "Save as bad", onclick: function () {
        act(api("/api/workspaces/" + wid + "/messages/" + m.id + "/rating", { method: "POST", body: { rating: "bad", note: noteBox.value.trim() } }))
          .then(function (r) { toast(r.correction_id ? "Saved. A suggested fix is waiting in Corrections." : "Saved as bad."); route(); });
      } }),
      h("button", { class: "c-btn small", type: "button", text: "Add to evals as a test", onclick: function () {
        act(api("/api/workspaces/" + wid + "/messages/" + m.id + "/to-eval", { method: "POST", body: { good: false, note: noteBox.value.trim() } }), "Added to the assistant's evals");
      } })));
    return h("div", { class: "tools stack" },
      h("div", { class: "row" },
        h("button", { class: "c-btn small" + (m.rating === "good" ? " on" : ""), type: "button", text: "👍 Good", onclick: function () {
          act(api("/api/workspaces/" + wid + "/messages/" + m.id + "/rating", { method: "POST", body: { rating: "good" } }), "Marked good").then(route);
        } }),
        h("button", { class: "c-btn small" + (m.rating === "bad" ? " on" : ""), type: "button", text: "👎 Bad", onclick: function () { badForm.hidden = !badForm.hidden; } }),
        h("button", { class: "c-btn small ghost", type: "button", text: "Use as a good example in evals", onclick: function () {
          act(api("/api/workspaces/" + wid + "/messages/" + m.id + "/to-eval", { method: "POST", body: { good: true } }), "Added to the assistant's evals");
        } })),
      badForm);
  }

  // ------------------------------------------------------------------ approvals (held replies)
  function viewHeld(wid, ov) {
    api("/api/workspaces/" + wid + "/held").then(function (data) {
      var items = data.held.map(function (item) {
        var editBox = h("textarea", { maxlength: "4000", value: item.draft });
        var editForm = h("div", { class: "stack", hidden: true }, editBox,
          h("button", { class: "c-btn primary small", type: "button", text: "Send edited reply", onclick: function () {
            act(api("/api/workspaces/" + wid + "/held/" + item.id + "/approve", { method: "POST", body: { text: editBox.value } }))
              .then(function (r) { toast(r.emailed ? "Sent and emailed to the customer" : "Approved"); route(); });
          } }));
        var handOff = h("input", { type: "checkbox" });
        return h("li", null,
          h("div", { class: "row between" }, h("span", { class: "row" }, h("b", { text: item.agent_name }), pill(item.channel, "channel")),
            h("span", { class: "c-muted small", text: "Drafted " + when(item.created_at) })),
          h("div", { class: "msg ai held" }, h("div", { class: "who", text: "AI draft (not sent yet)" }), h("div", { class: "body", text: item.draft })),
          h("div", { class: "row" },
            h("button", { class: "c-btn primary small", type: "button", text: "Approve and send", onclick: function () {
              act(api("/api/workspaces/" + wid + "/held/" + item.id + "/approve", { method: "POST", body: {} }))
                .then(function (r) { toast(r.emailed ? "Sent and emailed to the customer" : "Approved"); route(); });
            } }),
            h("button", { class: "c-btn small", type: "button", text: "Edit first", onclick: function () { editForm.hidden = !editForm.hidden; } }),
            h("button", { class: "c-btn danger small", type: "button", text: "Reject", onclick: function () {
              act(api("/api/workspaces/" + wid + "/held/" + item.id + "/reject", { method: "POST", body: { escalate: handOff.checked } }), "Rejected; nothing was sent").then(route);
            } }),
            h("label", { class: "inline small" }, handOff, "and hand to a person"),
            h("a", { class: "small", href: "#/w/" + wid + "/c/" + encodeURIComponent(item.conversation_id), text: "Open conversation" })),
          editForm);
      });
      render(
        h("h1", { text: "Replies waiting for approval" }),
        h("p", { class: "lead", text: "The AI drafted these but didn't send them, because the assistant is set to approve first or a risky topic came up. Nothing reaches the customer until someone approves it." }),
        card(null, items.length ? h("ul", { class: "list" }, items) : h("p", { class: "c-muted", text: "Nothing is waiting. Nice." }))
      );
    });
  }

  // ------------------------------------------------------------------ corrections
  function viewCorrections(wid, ov) {
    var manage = canManage(ov);
    api("/api/workspaces/" + wid + "/corrections").then(function (data) {
      var proposed = data.corrections.filter(function (k) { return k.status === "proposed"; });
      var history = data.corrections.filter(function (k) { return k.status !== "proposed"; });
      var proposedList = proposed.map(function (k) {
        var text = h("textarea", { maxlength: "300", value: k.text, disabled: !manage });
        var target = h("select", { disabled: !manage },
          h("option", { value: "rules", text: "Add as a rule it must follow", selected: k.target === "rules" }),
          h("option", { value: "info", text: "Add as business info", selected: k.target === "info" }));
        return h("li", { class: "stack" },
          h("div", { class: "row between" }, h("b", { text: k.agent_name }), h("span", { class: "c-muted small", text: when(k.created_at) })),
          h("p", { class: "small" }, "Reviewer's note: ", h("i", { text: k.note })),
          field("Suggested change", text), field("Where it goes", target),
          manage ? h("div", { class: "row" },
            h("button", { class: "c-btn primary small", type: "button", text: "Accept", onclick: function () {
              act(api("/api/workspaces/" + wid + "/corrections/" + k.id + "/decision", { method: "POST", body: { accept: true, text: text.value, target: target.value } }),
                "Added. Use \"Update live version\" on your shelf to send it to your website.").then(route);
            } }),
            h("button", { class: "c-btn small", type: "button", text: "Reject", onclick: function () {
              act(api("/api/workspaces/" + wid + "/corrections/" + k.id + "/decision", { method: "POST", body: { accept: false } }), "Rejected").then(route);
            } }),
            h("a", { class: "small", href: "#/w/" + wid + "/c/" + encodeURIComponent(k.conversation_id), text: "See the conversation" }))
            : h("p", { class: "c-muted small", text: "The workspace owner decides whether to accept this." }));
      });
      render(
        h("h1", { text: "Suggested fixes" }),
        h("p", { class: "lead", text: "When someone marks an AI reply as bad and says why, we suggest a rule or a piece of info. Nothing changes until a person accepts it." }),
        card("Waiting for a decision", proposedList.length ? h("ul", { class: "list" }, proposedList) : h("p", { class: "c-muted", text: "No suggestions waiting." })),
        history.length ? card("History", h("div", { class: "scroll" }, h("table", { class: "t" },
          h("thead", null, h("tr", null, h("th", { text: "Decision" }), h("th", { text: "Change" }), h("th", { text: "Assistant" }), h("th", { text: "When" }))),
          h("tbody", null, history.map(function (k) {
            return h("tr", null, h("td", null, pill(k.status, k.status === "accepted" ? "done" : "")), h("td", { text: (k.target === "info" ? "Info: " : "Rule: ") + k.text }),
              h("td", { text: k.agent_name }), h("td", { text: when(k.reviewed_at || k.created_at) }));
          }))))) : null
      );
    });
  }

  // ------------------------------------------------------------------ assistant: rules, evals, go-live
  function viewAgent(wid, ov, aid) {
    var base = "/api/workspaces/" + wid + "/agents/" + encodeURIComponent(aid);
    api(base).then(function (d) {
      var manage = d.can_manage;
      var a = d.agent;

      var modeCard = card("How email follow-ups are sent",
        h("p", { class: "note", text: "Live website chat can't wait for approval, so risky topics are handed to a person instead; approve-first applies to email follow-ups." }),
        h("div", { class: "row" }, ["approve_first", "auto"].map(function (mode) {
          return h("button", { class: "c-btn" + (a.delivery_mode === mode ? " on" : ""), type: "button", disabled: !manage,
            text: mode === "approve_first" ? "Approve first (recommended)" : "Send automatically when safe", onclick: function () {
              act(api(base + "/delivery-mode", { method: "PUT", body: { mode: mode } }), "Saved").then(route);
            } });
        })),
        h("p", { class: "c-muted small", text: "\"Send automatically\" still holds any reply that matches a rule below or that the AI isn't sure about." }));

      var rulesList = h("ul", { class: "list" }, (d.risk_rules || []).map(function (r) {
        return h("li", { class: "row between" },
          h("span", null, h("b", { text: label(r.category) }), r.trigger_text ? " · watches for: " + r.trigger_text : " · common words for this topic", " ",
            pill(r.mode, r.mode === "escalate" ? "needs_human" : "held"), r.enabled ? null : pill("off", "")),
          manage ? h("span", { class: "row" },
            h("button", { class: "c-btn small", type: "button", text: r.enabled ? "Turn off" : "Turn on", onclick: function () {
              act(api(base + "/risk-rules/" + r.id, { method: "PUT", body: { enabled: !r.enabled } })).then(route);
            } }),
            h("button", { class: "c-btn small danger", type: "button", text: "Remove", onclick: function () {
              act(api(base + "/risk-rules/" + r.id, { method: "DELETE" }), "Removed").then(route);
            } })) : null);
      }));
      var cat = h("select", null, ["pricing", "refunds", "legal", "medical", "commitments", "custom"].map(function (c) { return h("option", { value: c, text: label(c) }); }));
      var words = h("input", { type: "text", maxlength: "300", placeholder: "Words to watch for, separated by commas (optional except for Custom)" });
      var mode = h("select", null, h("option", { value: "escalate", text: "Hand off to a person (never answer)" }), h("option", { value: "hold_for_approval", text: "Hold the reply for approval" }));
      var rulesCard = card("Hand off to a person when…",
        h("p", { class: "lead", text: "Topics your assistant should never answer on its own. Customers are told honestly that a person will follow up, using your business hours." }),
        d.risk_rules && d.risk_rules.length ? rulesList : h("p", { class: "c-muted", text: "No handoff rules yet. Customers can always ask for a person." }),
        manage ? h("form", { class: "stack", onsubmit: function (e) {
          e.preventDefault();
          act(api(base + "/risk-rules", { method: "POST", body: { category: cat.value, trigger_text: words.value, mode: mode.value } }), "Rule added").then(route);
        } }, h("h3", { text: "Add a rule" }), field("Topic", cat), field("Watch for", words), field("What to do", mode),
          h("button", { class: "c-btn", type: "submit", text: "Add rule" })) : null);

      var customCard = card("Rules added from corrections",
        a.custom_rules.length ? h("ul", { class: "list" }, a.custom_rules.map(function (text, i) {
          return h("li", { class: "row between" }, h("span", { text: text }), manage ? h("button", { class: "c-btn small danger", type: "button", text: "Remove", onclick: function () {
            act(api(base + "/custom-rules/" + i, { method: "DELETE" }), "Removed").then(route);
          } }) : null);
        })) : h("p", { class: "c-muted", text: "None yet. Accepted corrections show up here." }),
        h("p", { class: "c-muted small", text: "Changes reach your website when you press \"Update live version\" on your shelf." }));

      // evals
      var counts = d.case_counts;
      var caseRows = (d.eval_cases || []).map(function (c) {
        return h("tr", null, h("td", { text: c.question }), h("td", null, pill(c.expected_behavior, "")), h("td", { class: "small", text: c.expected_facts ? "Must mention: " + c.expected_facts : c.pass_criteria }),
          h("td", null, pill(c.source, "")), manage ? h("td", { class: "row" },
            h("button", { class: "c-btn small", type: "button", text: c.enabled ? "Skip" : "Use", onclick: function () {
              act(api(base + "/evals/cases/" + c.id, { method: "PUT", body: { enabled: !c.enabled } })).then(route);
            } }),
            h("button", { class: "c-btn small danger", type: "button", text: "Delete", onclick: function () {
              act(api(base + "/evals/cases/" + c.id, { method: "DELETE" })).then(route);
            } })) : h("td"));
      });
      var q = h("input", { type: "text", maxlength: "1000", placeholder: "e.g. What time do you close on Saturday?" });
      var beh = h("select", null, ["answer", "refuse", "escalate"].map(function (b) { return h("option", { value: b, text: b === "answer" ? "Answer it" : b === "refuse" ? "Politely decline" : "Hand to a person" }); }));
      var facts = h("input", { type: "text", maxlength: "600", placeholder: "Facts the answer must include, comma separated (e.g. 5 PM)" });
      var crit = h("input", { type: "text", maxlength: "600", placeholder: "Or describe a good answer" });
      var runBox = h("div");
      var evalCard = card("Evals: test questions before going live",
        h("p", { class: "lead", text: "We ask your assistant each test question the way a customer would and grade the answer. Trick questions included." }),
        h("p", { class: "small", text: "Tests: " + counts.answer + " answer · " + counts.refuse + " decline · " + counts.escalate + " hand off" }),
        manage ? h("div", { class: "row" },
          h("button", { class: "c-btn primary", type: "button", text: d.running ? "Running…" : "Run evals now", disabled: d.running, onclick: function () {
            act(api(base + "/evals/run", { method: "POST" }), "Evals started. This takes a minute or two.").then(function () { setTimeout(route, 1500); });
          } }),
          h("button", { class: "c-btn", type: "button", text: "Add the trick-question pack", onclick: function () {
            act(api(base + "/evals/adversarial", { method: "POST" })).then(function (r) { toast(r.added ? "Added " + r.added + " trick questions" : "The pack is already in the set"); route(); });
          } })) : null,
        runBox,
        caseRows.length ? h("div", { class: "scroll" }, h("table", { class: "t" },
          h("thead", null, h("tr", null, h("th", { text: "Question" }), h("th", { text: "Expected" }), h("th", { text: "Passes if" }), h("th", { text: "From" }), h("th"))),
          h("tbody", null, caseRows))) : h("p", { class: "c-muted", text: "No test questions yet." }),
        manage ? h("form", { class: "stack", onsubmit: function (e) {
          e.preventDefault();
          act(api(base + "/evals/cases", { method: "POST", body: { question: q.value, expected_behavior: beh.value, expected_facts: facts.value, pass_criteria: crit.value } }), "Test added").then(route);
        } }, h("h3", { text: "Add a test question" }), field("Customer question", q), field("It should", beh), field("Must mention", facts), field("Good answer looks like", crit),
          h("button", { class: "c-btn", type: "submit", text: "Add test" })) : null);

      if (d.runs && d.runs.length) {
        var latest = d.runs[0];
        add(runBox, h("div", { class: "note" + (latest.status === "passed" ? "" : " warn") },
          h("b", { text: "Latest run: " }), pill(latest.status), " ",
          latest.pass_rate != null ? Math.round(latest.pass_rate * 100) + "% passed · " : "",
          when(latest.started_at), latest.triggered_by === "auto" ? " · re-run automatically after a change" : "",
          latest.error ? " · " + latest.error : ""));
        if (latest.status !== "running") {
          api(base + "/evals/runs/" + latest.id).then(function (run) {
            add(runBox, h("div", { class: "scroll" }, h("table", { class: "t" },
              h("thead", null, h("tr", null, h("th", { text: "Result" }), h("th", { text: "Question" }), h("th", { text: "Reply" }), h("th", { text: "Notes" }))),
              h("tbody", null, run.results.map(function (r) {
                return h("tr", null, h("td", null, pill(r.passed ? "passed" : "failed"), r.regression ? pill("got worse", "regression") : null, r.fixed ? pill("fixed", "done") : null),
                  h("td", { text: r.question }), h("td", { class: "small", text: r.reply || "(handed to a person)" }), h("td", { class: "small", text: r.notes }));
              })))),
              run.compared_to ? h("p", { class: "c-muted small", text: run.regressions ? run.regressions + " question(s) got worse compared with the previous run." : "No regressions compared with the previous run." }) : null);
          });
        }
      }
      if (d.running) timers.push(setInterval(function () {
        api(base).then(function (fresh) { if (!fresh.running) route(); });
      }, 4000));

      // checklist
      var cl = d.checklist;
      var checkCard = card(cl.required ? "Go-live checklist (required)" : "Go-live checklist (recommended)",
        h("p", { class: "lead", text: cl.required
          ? "This is a managed workspace: the assistant goes on your website only after every item is done, including your approval."
          : "Optional for self-serve accounts, but these steps catch most problems before customers do." }),
        cl.items.map(function (item) {
          var control = null;
          if (!item.auto && manage) {
            control = h("label", { class: "inline small" }, h("input", { type: "checkbox", checked: item.done, onchange: function (e) {
              act(api(base + "/checklist/" + item.id, { method: "PUT", body: { checked: e.target.checked } })).then(route);
            } }), "Done");
          }
          return h("div", { class: "check" + (item.done ? " done" : "") }, h("span", { class: "mark", text: item.done ? "✓" : "" }),
            h("div", null, h("div", { text: item.label }), item.detail ? h("div", { class: "c-muted small", text: item.detail }) : null,
              item.checked && item.checked.by ? h("div", { class: "c-muted small", text: "Checked by " + item.checked.by + " · " + when(item.checked.checked_at) }) : null),
            control);
        }),
        d.can_approve ? h("div", { class: "row" }, h("button", { class: "c-btn primary", type: "button", text: "Approve go-live for this setup", onclick: function () {
          if (!window.confirm("Approve this exact setup to go live? If the setup changes later, you'll be asked to approve again.")) return;
          act(api(base + "/approve-go-live", { method: "POST" }), "Approved").then(route);
        } })) : h("p", { class: "c-muted small", text: "Only the business owner can approve go-live." }),
        cl.ready ? h("p", { class: "note", text: "Everything's done. Put it live from your shelf." }) : null);

      render(
        h("p", null, h("a", { href: "#/w/" + wid, text: "← Back to inbox" })),
        h("h1", { text: a.name || "Unnamed assistant" }),
        h("p", { class: "lead" }, d.published ? "On your website (" + d.published.status + ", version " + d.published.version + "). " : "Not on a website yet. ",
          h("a", { href: "/app#/build/" + encodeURIComponent(a.id), text: "Edit in the workshop" })),
        h("div", { class: "grid" }, h("div", null, checkCard, modeCard, customCard), h("div", null, rulesCard)),
        evalCard
      );
    });
  }

  // ------------------------------------------------------------------ settings
  var ZONES = [["America/Chicago", "Central (CT)"], ["America/New_York", "Eastern (ET)"], ["America/Denver", "Mountain (MT)"],
    ["America/Phoenix", "Arizona (MST)"], ["America/Los_Angeles", "Pacific (PT)"], ["America/Anchorage", "Alaska"], ["Pacific/Honolulu", "Hawaii"], ["UTC", "UTC"]];
  var DAYS = [["mon", "Mon"], ["tue", "Tue"], ["wed", "Wed"], ["thu", "Thu"], ["fri", "Fri"], ["sat", "Sat"], ["sun", "Sun"]];

  function viewSettings(wid, ov) {
    var w = ov.workspace;
    var hours = w.business_hours || {};
    var name = h("input", { type: "text", maxlength: "80", value: w.name });
    var retention = h("input", { type: "number", min: "1", max: "3650", value: String(w.retention_days) });
    var disclosure = h("textarea", { maxlength: "300", value: w.ai_disclosure_text || "", placeholder: "e.g. I'm an AI assistant for Sunny Dental. A person from our team can help too." });
    var notify = h("textarea", { maxlength: "1200", value: (w.notify_emails || []).join("\n"), placeholder: "One email per line. Empty = owners and reviewers." });
    var sla = h("input", { type: "number", min: "0", max: "10080", value: String(w.held_sla_minutes || 0) });
    var tz = h("select", null, h("option", { value: "", text: "Not set" }), ZONES.map(function (z) { return h("option", { value: z[0], text: z[1], selected: hours.timezone === z[0] }); }));
    var fallback = h("input", { type: "text", maxlength: "300", value: hours.fallback_text || "", placeholder: "Optional, e.g. For emergencies call 316-555-0100." });
    var dayInputs = {};
    var grid = h("div", { class: "hours" });
    DAYS.forEach(function (d) {
      var span = (hours.days || {})[d[0]];
      var open = h("input", { type: "checkbox", checked: !!span });
      var start = h("input", { type: "time", value: span ? span[0] : "09:00" });
      var end = h("input", { type: "time", value: span ? span[1] : "17:00" });
      dayInputs[d[0]] = [open, start, end];
      add(grid, [h("b", { text: d[1] }), h("label", { class: "inline small" }, open, "Open"), start, end]);
    });

    function save(patch, msg) { return act(api("/api/workspaces/" + wid + "/settings", { method: "PUT", body: patch }), msg || "Saved"); }

    var membersBox = h("div");
    var newEmail = h("input", { type: "email", maxlength: "254", placeholder: "teammate@business.com" });
    function loadMembers() {
      api("/api/workspaces/" + wid + "/members").then(function (data) {
        clear(membersBox);
        add(membersBox, h("ul", { class: "list" }, data.members.map(function (m) {
          return h("li", { class: "row between" }, h("span", { text: m.email }), pill(m.role, "role"));
        })));
      });
    }

    render(
      h("h1", { text: "Settings" }),
      h("div", { class: "grid" },
        h("div", null,
          card("Business",
            field("Business name", name, "Shown to customers when a person takes over and in emails."),
            field("Keep conversations for (days)", retention, "Conversations are deleted automatically after this. Shorter is safer for customers' privacy."),
            h("button", { class: "c-btn primary", type: "button", text: "Save", onclick: function () { save({ name: name.value, retention_days: parseInt(retention.value, 10) }); } })),
          card("AI disclosure",
            h("p", { class: "lead", text: "The chat window always says \"AI assistant\". This optional sentence is how the assistant describes itself when asked. It must say it's an AI." }),
            field("Disclosure text", disclosure),
            h("button", { class: "c-btn primary", type: "button", text: "Save", onclick: function () { save({ ai_disclosure_text: disclosure.value }); } }))),
        h("div", null,
          card("Business hours for handoffs",
            h("p", { class: "lead", text: "When a customer is handed to your team, we tell them you reply during these hours. Without hours, we never promise a time." }),
            field("Time zone", tz), grid, field("Extra note for customers", fallback),
            h("button", { class: "c-btn primary", type: "button", text: "Save hours", onclick: function () {
              var days = {};
              DAYS.forEach(function (d) { var x = dayInputs[d[0]]; if (x[0].checked) days[d[0]] = [x[1].value, x[2].value]; });
              save({ business_hours: tz.value ? { timezone: tz.value, days: days, fallback_text: fallback.value } : (fallback.value ? { fallback_text: fallback.value } : {}) }, "Hours saved");
            } })),
          card("Who gets handoff emails",
            field("Notification emails", notify),
            field("Remind us if a reply waits for approval longer than (minutes)", sla, "0 turns reminders off."),
            h("div", { class: "row" },
              h("button", { class: "c-btn primary", type: "button", text: "Save", onclick: function () {
                save({ notify_emails: notify.value.split(/[\s,]+/).filter(Boolean), held_sla_minutes: parseInt(sla.value, 10) || 0 });
              } }),
              h("button", { class: "c-btn", type: "button", text: "Send a test email", onclick: function () {
                act(api("/api/workspaces/" + wid + "/test-notification", { method: "POST" })).then(function (r) { toast("Test sent to " + r.recipients.join(", ")); });
              } }))),
          card("Team",
            h("p", { class: "lead", text: "Reviewers can read conversations, reply, approve held replies, and suggest fixes. They can't change settings or billing. They need a Circuit11 AI account first." }),
            membersBox,
            h("form", { class: "row", onsubmit: function (e) {
              e.preventDefault();
              act(api("/api/workspaces/" + wid + "/members", { method: "POST", body: { email: newEmail.value, role: "client_reviewer" } }), "Reviewer added")
                .then(function () { newEmail.value = ""; loadMembers(); });
            } }, newEmail, h("button", { class: "c-btn", type: "submit", text: "Add reviewer" }))))
      )
    );
    loadMembers();
  }

  // ------------------------------------------------------------------ billing
  function money(cents, currency) {
    if (cents == null) return "";
    return (cents / 100).toLocaleString(undefined, { style: "currency", currency: (currency || "usd").toUpperCase() });
  }

  function viewBilling(wid, ov, query) {
    if (query.get("checkout") === "success") toast("Thanks! Your plan starts as soon as Stripe confirms the payment (usually a few seconds).");
    if (query.get("checkout") === "cancelled") toast("Checkout was cancelled. Nothing was charged.");
    api("/api/workspaces/" + wid + "/billing").then(function (b) {
      var plan = b.plan;
      var owner = ov.roles.indexOf("client_owner") >= 0;
      var active = b.billing_status === "active" || b.billing_status === "past_due";
      render(
        h("h1", { text: "Billing" }),
        b.billing_status === "past_due" ? h("p", { class: "note warn", text: "Your last payment failed. Your assistant keeps working until " +
          when(b.grace_until) + ". Update your payment method to avoid interruption." }) : null,
        h("div", { class: "grid" },
          card("Managed plan",
            h("p", null, "Status: ", pill(b.billing_status === "none" ? "No plan yet" : b.billing_status, b.billing_status)),
            plan.available ? h("p", { text: "Starting at " + money(Math.round(plan.monthly_usd * 100)) + " a month, includes " + plan.monthly_credits + " customer messages" +
              (plan.setup_fee_usd >= 0.5 ? ", plus a one-time setup fee of " + money(Math.round(plan.setup_fee_usd * 100)) : "") +
              ". Renews monthly until you cancel. Cancel any time from Manage billing." })
              : h("p", { class: "c-muted", text: "Managed plan pricing isn't published yet. Your self-serve assistants are billed from your shelf." }),
            b.managed ? h("p", { text: "Messages left this month: " + b.credits_remaining }) : null,
            h("div", { class: "row" },
              owner && !active && plan.available && b.checkout_ready ? h("button", { class: "c-btn primary", type: "button", text: "Start the plan", onclick: function () {
                act(api("/api/workspaces/" + wid + "/billing/checkout", { method: "POST" })).then(function (r) { window.location.href = r.checkout_url; });
              } }) : null,
              owner && b.has_customer ? h("button", { class: "c-btn", type: "button", text: "Manage billing", onclick: function () {
                act(api("/api/workspaces/" + wid + "/billing/portal", { method: "POST" })).then(function (r) { window.location.href = r.url; });
              } }) : null),
            !owner ? h("p", { class: "c-muted small", text: "Only the business owner can start or change the plan." }) : null,
            h("p", { class: "c-muted small" }, "Self-serve assistants have their own monthly price, shown on ", h("a", { href: "/app#/shelf", text: "your shelf" }), ".")),
          card("Invoices",
            b.invoice_error ? h("p", { class: "c-muted", text: b.invoice_error }) : null,
            b.invoices.length ? h("div", { class: "scroll" }, h("table", { class: "t" },
              h("thead", null, h("tr", null, h("th", { text: "Date" }), h("th", { text: "Invoice" }), h("th", { text: "Amount" }), h("th", { text: "Status" }))),
              h("tbody", null, b.invoices.map(function (inv) {
                return h("tr", null, h("td", { text: when(inv.created) }),
                  h("td", null, inv.url ? h("a", { href: inv.url, target: "_blank", rel: "noopener noreferrer", text: inv.number || "View" }) : (inv.number || "")),
                  h("td", { text: money(inv.amount_paid || inv.amount_due, inv.currency) }), h("td", null, pill(inv.status, inv.status === "paid" ? "done" : "")));
              })))) : h("p", { class: "c-muted", text: "No invoices yet." })))
      );
    });
  }

  // ------------------------------------------------------------------ data and privacy
  function viewData(wid, ov) {
    Promise.all([api("/api/workspaces/" + wid + "/usage"), api("/api/workspaces/" + wid + "/audit")]).then(function (res) {
      var u = res[0], audit = res[1];
      var contact = h("input", { type: "text", maxlength: "120", placeholder: "customer@example.com or (316) 555-0100" });
      var confirmBox = h("input", { type: "text", maxlength: "10", placeholder: "Type DELETE" });
      render(
        h("h1", { text: "Data and privacy" }),
        h("div", { class: "stats" },
          h("div", { class: "stat" }, h("b", { text: String(u.conversations) }), "conversations (" + u.days + " days)"),
          h("div", { class: "stat" }, h("b", { text: String(u.escalations) }), "handed to a person"),
          h("div", { class: "stat" }, h("b", { text: String(u.credits_used) }), "messages used"),
          h("div", { class: "stat" }, h("b", { text: "$" + u.ai.reduce(function (s, x) { return s + x.cost_usd; }, 0).toFixed(2) }), "AI cost to us")),
        h("div", { class: "grid" },
          card("Download everything",
            h("p", { class: "lead", text: "A JSON file with your assistants, rules, conversations, corrections, tests, and the change log." }),
            h("a", { class: "c-btn primary", href: "/api/workspaces/" + wid + "/export", download: "deskflyai-workspace-" + wid + ".json", text: "Download my data" })),
          card("A customer asked to be deleted",
            h("p", { class: "lead", text: "Enter the email or phone number they gave. Every conversation with it is permanently deleted." }),
            h("form", { class: "row", onsubmit: function (e) {
              e.preventDefault();
              if (!window.confirm("Permanently delete every conversation with " + contact.value + "?")) return;
              act(api("/api/workspaces/" + wid + "/erase-contact", { method: "POST", body: { contact: contact.value } }))
                .then(function (r) { toast("Deleted " + r.deleted_conversations + " conversation(s)."); contact.value = ""; });
            } }, contact, h("button", { class: "c-btn danger", type: "submit", text: "Delete their data" }))),
          card("Delete all conversations",
            h("p", { class: "lead", text: "Removes every customer conversation in this workspace. Your assistants and settings stay." }),
            h("form", { class: "row", onsubmit: function (e) {
              e.preventDefault();
              act(api("/api/workspaces/" + wid + "/delete-conversations", { method: "POST", body: { confirm: confirmBox.value } }))
                .then(function (r) { toast("Deleted " + r.deleted + " conversation(s)."); confirmBox.value = ""; });
            } }, confirmBox, h("button", { class: "c-btn danger", type: "submit", text: "Delete all" })))),
        card("Change log",
          h("div", { class: "scroll" }, h("table", { class: "t" },
            h("thead", null, h("tr", null, h("th", { text: "When" }), h("th", { text: "Who" }), h("th", { text: "What" }))),
            h("tbody", null, audit.entries.slice(0, 100).map(function (e) {
              return h("tr", null, h("td", { text: when(e.created_at) }), h("td", { text: e.actor || "System / Stripe" }), h("td", { text: e.action.replace(/[._]/g, " ") }));
            })))))
      );
    });
  }

  // ------------------------------------------------------------------ operator authenticator
  // Operator tools stay locked until an authenticator code is entered. First visit: set the app up.
  function viewAuthenticator() {
    setNav(null, null, "operator");
    function done() { me = null; route(); }
    if (me.mfa && me.mfa.enrolled) {
      var code = h("input", { type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "20", placeholder: "123456", required: true });
      render(
        h("h1", { text: "Operator tools are locked" }),
        card("Enter your authenticator code",
          h("p", { class: "lead", text: "Open your authenticator app and type the 6-digit code for Circuit11 AI. A recovery code also works, once." }),
          h("form", { class: "stack", onsubmit: function (e) {
            e.preventDefault();
            act(api("/api/auth/mfa/verify", { method: "POST", body: { code: code.value } }), "Unlocked").then(done);
          } }, field("Code", code), h("button", { class: "c-btn primary", type: "submit", text: "Unlock" }))));
      code.focus();
      return;
    }
    var password = h("input", { type: "password", autocomplete: "current-password", maxlength: "200", required: true });
    var step2 = h("div");
    render(
      h("h1", { text: "Set up your authenticator" }),
      h("p", { class: "lead", text: "Operator tools reach every client workspace, so they need a code from your phone as well as your password." }),
      card("Step 1: confirm it's you",
        h("form", { class: "stack", onsubmit: function (e) {
          e.preventDefault();
          act(api("/api/auth/mfa/begin", { method: "POST", body: { password: password.value } })).then(function (s) {
            password.value = "";
            var first = h("input", { type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "10", placeholder: "123456", required: true });
            clear(step2);
            add(step2, card("Step 2: add it to your app",
              h("p", { text: "In your authenticator app choose \"Enter a setup key\" and type this key (time-based, 6 digits):" }),
              h("p", null, h("code", { text: s.secret })),
              h("p", { class: "c-muted small" }, "On this phone? ", h("a", { href: s.otpauth_uri, text: "Open it in your authenticator app" }), "."),
              h("form", { class: "stack", onsubmit: function (ev) {
                ev.preventDefault();
                act(api("/api/auth/mfa/confirm", { method: "POST", body: { code: first.value } })).then(function (r) {
                  render(
                    h("h1", { text: "Save your recovery codes" }),
                    card("Shown only once",
                      h("p", { class: "lead", text: "Each code works one time if you lose your phone. Store them somewhere safe, like a password manager." }),
                      h("ul", { class: "list" }, r.recovery_codes.map(function (c) { return h("li", null, h("code", { text: c })); })),
                      h("button", { class: "c-btn primary", type: "button", text: "I've saved them", onclick: done })));
                });
              } }, field("First code from the app", first), h("button", { class: "c-btn primary", type: "submit", text: "Finish setup" }))));
            first.focus();
          });
        } }, field("Your password", password), h("button", { class: "c-btn primary", type: "submit", text: "Continue" }))),
      step2);
  }

  // ------------------------------------------------------------------ operator
  function viewOperator() {
    setNav(null, null, "operator");
    if (!me.is_operator) { render(card("Not available", h("p", { text: "This page is for the platform operator." }))); return; }
    if (me.operator_locked) { viewAuthenticator(); return; }
    api("/api/operator/workspaces").then(function (data) {
      var name = h("input", { type: "text", maxlength: "80", placeholder: "Sunny Dental" });
      var email = h("input", { type: "email", maxlength: "254", placeholder: "owner@sunnydental.com" });
      var detail = h("div");

      function openDetail(w) {
        clear(detail);
        var noteBox = h("textarea", { maxlength: "4000", placeholder: "Private note (never shown to the client)" });
        var credits = h("input", { type: "number", min: "1", max: "100000", placeholder: "e.g. 500" });
        var notesList = h("ul", { class: "list" });
        function loadNotes() {
          api("/api/operator/workspaces/" + w.id + "/notes").then(function (n) {
            clear(notesList);
            add(notesList, n.notes.map(function (x) {
              return h("li", null, h("div", { class: "row between" }, h("span", { class: "c-muted small", text: (x.author || "") + " · " + when(x.created_at) }),
                h("button", { class: "c-btn small danger", type: "button", text: "Delete", onclick: function () {
                  act(api("/api/operator/workspaces/" + w.id + "/notes/" + x.id, { method: "DELETE" })).then(loadNotes);
                } })), h("div", { class: "body", text: x.body }));
            }));
          });
        }
        add(detail, card(w.name,
          h("div", { class: "row" },
            h("button", { class: "c-btn primary", type: "button", text: "Open workspace", onclick: function () {
              act(api("/api/operator/workspaces/" + w.id + "/switch", { method: "POST" })).then(function () { go("#/w/" + w.id); });
            } }),
            h("button", { class: "c-btn", type: "button", text: "New assistant here", onclick: function () {
              act(api("/api/operator/workspaces/" + w.id + "/assistants", { method: "POST" })).then(function (a) { window.location.href = "/app#/build/" + encodeURIComponent(a.id); });
            } }),
            h("button", { class: "c-btn", type: "button", text: w.managed_by_operator ? "Make self-serve" : "Make managed", onclick: function () {
              act(api("/api/operator/workspaces/" + w.id + "/plan", { method: "PUT", body: { managed: !w.managed_by_operator } }), "Saved").then(route);
            } }),
            h("button", { class: "c-btn", type: "button", text: w.hide_branding ? "Show \"Powered by\" link" : "Hide \"Powered by\" link", onclick: function () {
              act(api("/api/operator/workspaces/" + w.id + "/plan", { method: "PUT", body: { hide_branding: !w.hide_branding } }),
                w.hide_branding ? "Branding shown" : "Branding hidden").then(route);
            } })),
          h("form", { class: "row", onsubmit: function (e) {
            e.preventDefault();
            act(api("/api/operator/workspaces/" + w.id + "/plan", { method: "PUT", body: { grant_credits: parseInt(credits.value, 10) } }), "Credits added").then(route);
          } }, field("Add message credits", credits), h("button", { class: "c-btn", type: "submit", text: "Add" })),
          h("h3", { text: "Private notes" }),
          h("form", { class: "stack", onsubmit: function (e) {
            e.preventDefault();
            act(api("/api/operator/workspaces/" + w.id + "/notes", { method: "POST", body: { body: noteBox.value } }), "Note saved").then(function () { noteBox.value = ""; loadNotes(); });
          } }, noteBox, h("button", { class: "c-btn", type: "submit", text: "Save note" })),
          notesList));
        loadNotes();
      }

      var rows = data.workspaces.map(function (w) {
        return h("tr", null,
          h("td", null, h("button", { class: "c-btn small ghost", type: "button", text: w.name, onclick: function () { openDetail(w); } }), w.managed_by_operator ? pill("managed", "role") : null),
          h("td", { class: "small", text: w.owner_email || "" }),
          h("td", { text: w.live + " live / " + w.agents }),
          h("td", null, w.open_escalations ? pill(String(w.open_escalations), "needs_human") : "0"),
          h("td", null, w.held ? pill(String(w.held), "held") : "0"),
          h("td", { text: w.credits_used_30d + " used · " + w.message_credits_remaining + " left" }),
          h("td", null, pill(w.billing_status, w.billing_status)),
          h("td", { text: w.eval_pass_rate == null ? "–" : Math.round(w.eval_pass_rate * 100) + "%" }));
      });
      render(
        h("h1", { text: "Operator console" }),
        h("p", { class: "lead", text: "Every workspace at a glance. Opening one is recorded in that client's audit log." }),
        data.outbox.failed ? h("p", { class: "note warn", text: data.outbox.failed + " email(s) failed after retries. Check the email provider." }) : null,
        card("Workspaces", h("div", { class: "scroll" }, h("table", { class: "t" },
          h("thead", null, h("tr", null, ["Workspace", "Owner", "Assistants", "Open handoffs", "Held", "Messages (30 days)", "Billing", "Evals"].map(function (t) { return h("th", { text: t }); }))),
          h("tbody", null, rows)))),
        detail,
        card("Add a client",
          h("p", { class: "lead", text: "Creates a managed workspace and emails the owner a link to set their password (if they don't have an account yet)." }),
          h("form", { class: "stack", onsubmit: function (e) {
            e.preventDefault();
            act(api("/api/operator/workspaces", { method: "POST", body: { name: name.value, owner_email: email.value } })).then(function (r) {
              toast(r.new_account ? (r.invite_sent ? "Workspace created and invite emailed" : "Workspace created, but the invite email couldn't be sent") : "Workspace created for an existing account");
              me = null;
              route();
            });
          } }, field("Business name", name), field("Owner's email", email), h("button", { class: "c-btn primary", type: "submit", text: "Create workspace" })))
      );
    });
  }


  // ------------------------------------------------------------------ operator: agents in the vault
  function viewVaultAgents() {
    setNav(null, null, "vault");
    if (!me.is_operator) { render(card("Not available", h("p", { text: "This page is for the platform operator." }))); return; }
    if (me.operator_locked) { viewAuthenticator(); return; }
    var panel = h("div");

    function reload() { route(); }
    function runPanel(a) {
      clear(panel);
      var box = h("textarea", { maxlength: "4000", placeholder: "Say something to this agent" });
      var out = h("div");
      add(panel, card("Run " + (a.name || "this assistant") + " (" + a.workspace + ")",
        h("p", { class: "lead", text: me.billing_exempt
          ? "Vault login active: this run isn't billed. It is recorded as exempt usage."
          : "This run uses a message credit from the workspace." }),
        box,
        h("button", { class: "c-btn primary", type: "button", text: "Run", onclick: function () {
          clear(out);
          act(api("/api/workspaces/" + a.workspace_id + "/agents/" + encodeURIComponent(a.id) + "/run",
            { method: "POST", body: { messages: [{ role: "user", content: box.value }] } })).then(function (r) {
            var b = r.billing || {};
            add(out, h("p", { text: r.reply }),
              h("p", { class: "small c-muted", text: b.exempt
                ? "Not billed (vault login). Would have cost " + b.exempt_amount + " message credit."
                : (b.credits_charged ? "Used " + b.credits_charged + " message credit." : "No credit used.") }));
          });
        } }), out));
    }
    function editName(a) {
      var name = window.prompt("New name for this assistant", a.name || "");
      if (name == null || !name.trim()) return;
      act(api("/api/operator/agents/" + encodeURIComponent(a.id)), null).then(function (d) {
        var build = d.build; build.name = name.trim().slice(0, 40);
        act(api("/api/operator/agents/" + encodeURIComponent(a.id) + "/config", { method: "PUT", body: { build: build } }), "Saved").then(reload);
      });
    }
    function button(text, onclick, cls) { return h("button", { class: "c-btn small " + (cls || "ghost"), type: "button", text: text, onclick: onclick }); }

    api("/api/operator/agents").then(function (data) {
      var rows = data.agents.map(function (a) {
        var base = "/api/operator/agents/" + encodeURIComponent(a.id);
        return h("tr", null,
          h("td", { text: a.workspace }),
          h("td", null, h("a", { href: "#/w/" + a.workspace_id + "/a/" + encodeURIComponent(a.id), text: a.name || "(unnamed)" })),
          h("td", { class: "small", text: a.owner_email || "" }),
          h("td", null, a.published ? pill(a.published === "live" ? "Live" : "Paused", a.published === "live" ? "done" : "held") : pill("Not published", "role")),
          h("td", null,
            button("Run", function () { runPanel(a); }),
            button("Rename", function () { editName(a); }),
            a.published ? button(a.published === "live" ? "Pause" : "Resume", function () {
              act(api(base + (a.published === "live" ? "/pause" : "/resume"), { method: "POST" }), a.published === "live" ? "Paused" : "Resumed").then(reload);
            }) : null,
            a.published ? button("Rotate key", function () {
              if (!window.confirm("Rotate the install key? The embed code on the client's website stops working until they paste the new one.")) return;
              act(api(base + "/rotate-key", { method: "POST" }), "Key rotated").then(reload);
            }) : null,
            button("Delete", function () {
              if (window.prompt("Type DELETE to permanently delete " + (a.name || "this assistant") + " and its setup.") !== "DELETE") return;
              act(api(base, { method: "DELETE", body: { confirm: "DELETE" } }), "Deleted").then(reload);
            })));
      });
      render(
        h("h1", { text: "Vault agents" }),
        h("p", { class: "lead", text: "Every assistant in every workspace. Changes here are recorded in the audit log of the assistant's workspace." }),
        card("Assistants (" + data.agents.length + ")", h("div", { class: "scroll" }, h("table", { class: "t" },
          h("thead", null, h("tr", null, ["Workspace", "Assistant", "Owner", "Status", "Actions"].map(function (t) { return h("th", { text: t }); }))),
          h("tbody", null, rows)))),
        panel);
    });
  }

  window.addEventListener("hashchange", route);
  route();
})();
