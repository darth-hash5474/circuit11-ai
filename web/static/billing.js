// The billing panel for one assistant: plan, next charge, card on file, recent invoices.
// Changing the card or cancelling goes through Stripe's secure portal. Uses helpers from app.js
// ($, apiJSON, toast). All text goes in via textContent.
"use strict";

function bEl(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

function money(cents) {
  return `$${((cents || 0) / 100).toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 2 })}`;
}

function dateOf(seconds) {
  return seconds ? new Date(seconds * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : "";
}

const BILLING_STATUS = {
  active: "Active", past_due: "Payment past due", unpaid: "Unpaid", incomplete: "Incomplete",
  canceled: "Canceled", checkout_pending: "Checkout not finished", inactive: "Not subscribed",
};

function billingRow(label, value) {
  const row = bEl("div", "bill-row");
  row.append(bEl("span", "muted", label), bEl("strong", null, value));
  return row;
}

async function openBilling(id, name, openPortal) {
  $("billing-title").textContent = `Billing for ${name || "your assistant"}`;
  $("billing-close").innerHTML = window.icon("x", 16);
  $("billing-overlay").hidden = false;
  document.body.classList.add("no-scroll");
  const body = $("billing-body");
  body.replaceChildren(bEl("p", "muted", "Loading…"));
  try {
    const d = await apiJSON(`/api/assistants/${encodeURIComponent(id)}/billing-details`);
    const sec = bEl("section", "launch-sec");
    const status = BILLING_STATUS[d.status] || d.status;
    sec.append(bEl("h3", null, "Your plan"));
    sec.append(billingRow("Status", d.cancel_at_period_end ? `${status} · ends at period close` : status));
    if (d.amount_cents) sec.append(billingRow("Price", `${money(d.amount_cents)} / month`));
    if (d.next_charge && !d.cancel_at_period_end) sec.append(billingRow("Next charge", dateOf(d.next_charge)));
    if (d.next_charge && d.cancel_at_period_end) sec.append(billingRow("Access until", dateOf(d.next_charge)));
    if (d.card) {
      const brand = (d.card.brand || "Card").replace(/^./, (c) => c.toUpperCase());
      sec.append(billingRow("Card", `${brand} ending ${d.card.last4}  (exp ${d.card.exp_month}/${String(d.card.exp_year).slice(-2)})`));
    }
    if (d.paid_via === "link") sec.append(bEl("p", "muted", "This assistant was paid for through a payment link."));
    if (!d.stripe_ok) sec.append(bEl("p", "muted", "Some details aren't available right now. Stripe's secure page below still has everything."));
    const parts = [sec];

    if (d.invoices && d.invoices.length) {
      const inv = bEl("section", "launch-sec");
      inv.append(bEl("h3", null, "Recent payments"));
      d.invoices.forEach((i) => {
        const row = bEl("div", "bill-row");
        row.append(bEl("span", "muted", `${dateOf(i.date)} · ${i.status || ""}`));
        const right = bEl("strong", null, money(i.amount_cents));
        row.append(right);
        if (i.url && /^https:\/\//.test(i.url)) {
          const link = bEl("a", "bill-link", "Receipt");
          link.href = i.url; link.target = "_blank"; link.rel = "noopener noreferrer";
          row.append(link);
        }
        inv.append(row);
      });
      parts.push(inv);
    }

    if (d.can_manage) {
      const act = bEl("section", "launch-sec");
      act.append(bEl("h3", null, "Change or cancel"));
      act.append(bEl("p", "muted", "Update your card, download invoices, or cancel. This opens Stripe's secure page."));
      const btn = bEl("button", "btn", "Update card or cancel");
      btn.type = "button";
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try { await openPortal(); } catch (err) { toast(err.message); btn.disabled = false; }
      });
      act.append(btn);
      parts.push(act);
    }
    body.replaceChildren(...parts);
  } catch (err) {
    body.replaceChildren(bEl("p", "error", err.message));
  }
}

function closeBilling() {
  $("billing-overlay").hidden = true;
  document.body.classList.remove("no-scroll");
}

document.addEventListener("DOMContentLoaded", () => {
  $("billing-close").addEventListener("click", closeBilling);
  $("billing-overlay").addEventListener("click", (e) => { if (e.target.id === "billing-overlay") closeBilling(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("billing-overlay").hidden) closeBilling(); });
});
