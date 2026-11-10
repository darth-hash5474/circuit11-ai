// The embedded Stripe payment form. Card details go from Stripe's iframe straight to Stripe.
(function () {
  var mount = document.getElementById("checkout");
  var errorBox = document.getElementById("pay-error");
  if (!mount) return;

  function fail(message) {
    mount.hidden = true;
    errorBox.hidden = false;
    errorBox.textContent = message + " ";
    var link = document.createElement("a");
    link.href = "/app#/shelf";
    link.textContent = "Back to my shelf";
    errorBox.appendChild(link);
  }

  if (typeof Stripe !== "function") {
    fail("The secure payment form couldn't load. Check your connection or any content blocker, then try again.");
    return;
  }

  var aid = mount.getAttribute("data-aid");
  var stripe = Stripe(mount.getAttribute("data-key"));

  async function fetchClientSecret() {
    var res = await fetch("/api/assistants/" + encodeURIComponent(aid) + "/checkout-secret", {
      method: "POST", headers: { "x-deskflyai": "1", "content-type": "application/json" }, body: "{}",
      credentials: "same-origin",
    });
    var data = await res.json().catch(function () { return {}; });
    if (!res.ok) throw new Error(data.detail || data.error || "Couldn't load the payment form.");
    return data.client_secret;
  }

  stripe.initEmbeddedCheckout({ fetchClientSecret: fetchClientSecret }).then(function (checkout) {
    mount.textContent = "";
    checkout.mount("#checkout");
  }).catch(function (err) {
    fail(err && err.message ? err.message : "Couldn't load the payment form.");
  });
})();
