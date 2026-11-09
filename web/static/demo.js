"use strict";

(() => {
  const scenario = document.body.dataset.scenario;
  const form = document.getElementById("chat-form");
  const input = document.getElementById("chat-input");
  const messagesEl = document.getElementById("chat-messages");
  const statusEl = document.getElementById("chat-status");
  const suggestions = document.getElementById("suggestions");
  const messages = [];
  let busy = false;

  function addBubble(role, content) {
    const bubble = document.createElement("p");
    bubble.className = `chat-bubble ${role === "user" ? "user-bubble" : "assistant-bubble"}`;
    bubble.textContent = content;
    messagesEl.appendChild(bubble);
    messagesEl.scrollTop = messagesEl.scrollHeight;
    return bubble;
  }

  async function send(text) {
    const content = text.trim();
    if (!content || busy) return;
    busy = true;
    input.disabled = true;
    addBubble("user", content);
    messages.push({ role: "user", content });
    statusEl.textContent = "Thinking…";
    if (suggestions) suggestions.hidden = true;
    try {
      const response = await fetch(`/api/demo-sites/${encodeURIComponent(scenario)}/chat`, {
        method: "POST",
        headers: { "content-type": "application/json", "x-cortexmods": "1" },
        body: JSON.stringify({ messages: messages.slice(-16) }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || data.error || "The assistant couldn't reply. Try again.");
      const reply = typeof data.reply === "string" ? data.reply : "I couldn't make a reply just now.";
      addBubble("assistant", reply);
      messages.push({ role: "assistant", content: reply });
      if (data.fallback) statusEl.textContent = "Practice reply · AI provider unavailable";
      else statusEl.textContent = "Sample assistant · actions are not performed";
    } catch (error) {
      statusEl.textContent = error.message || "Connection issue. Please try again.";
    } finally {
      busy = false;
      input.disabled = false;
      input.focus();
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const text = input.value;
    input.value = "";
    send(text);
  });

  suggestions.addEventListener("click", (event) => {
    const button = event.target.closest("button.suggestion");
    if (!button) return;
    send(button.textContent);
  });
})();
