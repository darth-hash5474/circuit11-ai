// Draws the agent "minifig" from the current build. Pure function of state + catalog.
// Every part carries a data-key; parts whose key is new since the last render get the
// .snap class, so only what you just added animates onto the figure.
"use strict";

(function () {
  const SKIN = "#FFD24D";
  const LEGS = "#2B2E38";
  const ORBIT = [[38, 118], [222, 118], [26, 190], [234, 190], [46, 258], [214, 258]];
  const STUDS = [62, 85, 108, 131, 154, 177, 200];
  const STUD_COLORS = ["#2F6FED", "#E8553D", "#1AAE7A", "#F2A900", "#8B5CF6", "#0EA5B7", "#EC4899"];

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function shade(hex, amt) {
    const n = parseInt(hex.slice(1), 16);
    const f = (v) => Math.max(0, Math.min(255, v + amt));
    return "#" + [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((v) => f(v).toString(16).padStart(2, "0")).join("");
  }

  function iconAt(name, x, y, size, color) {
    const body = (window.ICONS || {})[name] || "";
    return `<svg x="${x}" y="${y}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" ` +
      `stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`;
  }

  const FACES = {
    friendly: `<circle cx="118" cy="108" r="3.6" fill="#1E2028"/><circle cx="142" cy="108" r="3.6" fill="#1E2028"/>
      <path d="M115 119 Q130 133 145 119" fill="none" stroke="#1E2028" stroke-width="3" stroke-linecap="round"/>`,
    professional: `<rect x="108" y="101" width="18" height="13" rx="4" fill="none" stroke="#1E2028" stroke-width="2.4"/>
      <rect x="134" y="101" width="18" height="13" rx="4" fill="none" stroke="#1E2028" stroke-width="2.4"/>
      <path d="M126 106h8" stroke="#1E2028" stroke-width="2.4"/>
      <circle cx="117" cy="107.5" r="2.4" fill="#1E2028"/><circle cx="143" cy="107.5" r="2.4" fill="#1E2028"/>
      <path d="M120 124 Q130 128 140 124" fill="none" stroke="#1E2028" stroke-width="2.6" stroke-linecap="round"/>`,
    playful: `<path d="M112 108 Q118 103 124 108" fill="none" stroke="#1E2028" stroke-width="3" stroke-linecap="round"/>
      <circle cx="142" cy="107" r="3.8" fill="#1E2028"/>
      <path d="M114 118 Q130 136 146 118 Z" fill="#1E2028"/><path d="M122 126 Q130 131 138 126" fill="#E8553D"/>`,
    concise: `<circle cx="118" cy="109" r="2.8" fill="#1E2028"/><circle cx="142" cy="109" r="2.8" fill="#1E2028"/>
      <path d="M123 123h14" stroke="#1E2028" stroke-width="3" stroke-linecap="round"/>`,
  };

  function parts(state, cat) {
    const base = cat.bases.find((b) => b.id === state.base);
    const color = base ? base.color : null;
    const out = [];
    const add = (key, svg) => out.push({ key, svg });

    // Display stand + integration studs
    add("stand", `<ellipse cx="130" cy="300" rx="104" ry="22" class="fig-stand"/>
      <ellipse cx="130" cy="294" rx="104" ry="22" class="fig-stand-top"/>`);
    STUDS.forEach((x, i) => {
      const integ = state.integrations[i];
      const fill = integ ? STUD_COLORS[i % STUD_COLORS.length] : null;
      add(integ ? `stud:${integ}` : `stud-empty:${i}`,
        integ
          ? `<g><ellipse cx="${x}" cy="296" rx="9" ry="5" fill="${shade(fill, -40)}"/><ellipse cx="${x}" cy="292" rx="9" ry="5" fill="${fill}"/></g>`
          : `<ellipse cx="${x}" cy="292" rx="9" ry="5" class="fig-stud-empty"/>`);
    });
    // Name plate (user text: escaped)
    const name = (state.name || "").trim();
    add(`plate:${name}`, `<g><rect x="78" y="310" width="104" height="22" rx="6" class="fig-plate"/>
      <text x="130" y="325.5" text-anchor="middle" class="fig-plate-text">${esc(name.slice(0, 16) || "Your agent")}</text></g>`);

    if (!base && !state.personality) {
      add("ghost", `<g class="fig-ghost">
        <rect x="100" y="78" width="60" height="62" rx="20"/><rect x="92" y="148" width="76" height="80" rx="10"/>
        <rect x="104" y="230" width="22" height="58" rx="5"/><rect x="134" y="230" width="22" height="58" rx="5"/>
        <text x="130" y="196" text-anchor="middle">?</text></g>`);
      return out;
    }

    // Backpack (behind the body)
    const k = state.knowledge.length;
    if (k) {
      add(`pack:${Math.min(k, 9)}`, `<g><rect x="80" y="150" width="100" height="78" rx="14" fill="#8A6343"/>
        <rect x="80" y="150" width="100" height="78" rx="14" fill="none" stroke="#6E4E34" stroke-width="2"/>
        <circle cx="190" cy="152" r="13" class="fig-badge"/>
        <text x="190" y="157" text-anchor="middle" class="fig-badge-text">${k}</text></g>`);
    }

    // Legs + hips
    add("legs", `<g><rect x="100" y="222" width="60" height="16" rx="4" fill="${shade(LEGS, 20)}"/>
      <rect x="102" y="232" width="25" height="58" rx="5" fill="${LEGS}"/><rect x="133" y="232" width="25" height="58" rx="5" fill="${LEGS}"/></g>`);

    // Torso + arms in the base color (or a ghost if no base yet)
    if (color) {
      const dark = shade(color, -35);
      add(`torso:${state.base}`, `<g>
        <rect x="64" y="154" width="24" height="62" rx="11" fill="${dark}" transform="rotate(8 76 154)"/>
        <rect x="172" y="154" width="24" height="62" rx="11" fill="${dark}" transform="rotate(-8 184 154)"/>
        <circle cx="72" cy="222" r="10" fill="${SKIN}"/><circle cx="188" cy="222" r="10" fill="${SKIN}"/>
        <path d="M96 150 H164 L174 226 H86 Z" fill="${color}"/>
        <path d="M96 150 H164 L166 162 H94 Z" fill="${shade(color, 25)}"/>
        <circle cx="130" cy="190" r="19" fill="#fff"/>
        ${iconAt(base.emblem, 118, 178, 24, color)}</g>`);
    } else {
      add("torso-ghost", `<g class="fig-ghost"><path d="M96 150 H164 L174 226 H86 Z"/></g>`);
    }

    // Heart-shield: always present (locked guardrails), brighter with more guardrails
    const extra = Math.max(0, state.guardrails.length - 2);
    add(`shield:${extra}`, `<g><path d="M156 160l9 3.5v6.4c0 5.4-3.8 9.7-9 11.1-5.2-1.4-9-5.7-9-11.1v-6.4z"
      fill="${extra ? "#1AAE7A" : "#C9CED8"}" stroke="#fff" stroke-width="2"/>
      ${extra ? `<text x="156" y="176" text-anchor="middle" class="fig-shield-text">${extra}</text>` : ""}</g>`);

    // Neck + head + face
    add("head", `<g><rect x="120" y="136" width="20" height="16" rx="3" fill="${shade(SKIN, -25)}"/>
      <rect x="116" y="70" width="28" height="14" rx="5" fill="${shade(SKIN, -15)}"/>
      <rect x="99" y="80" width="62" height="60" rx="20" fill="${SKIN}"/></g>`);
    add(`face:${state.personality || "none"}`, state.personality
      ? `<g>${FACES[state.personality] || ""}</g>`
      : `<text x="130" y="118" text-anchor="middle" class="fig-face-q">?</text>`);

    // Skills orbit the figure as tool badges
    state.skills.slice(0, ORBIT.length).forEach((id, i) => {
      const skill = cat.skills.find((s) => s.id === id);
      const [x, y] = ORBIT[i];
      add(`skill:${id}`, `<g><circle cx="${x}" cy="${y}" r="19" class="fig-tool"/>
        ${iconAt(skill ? skill.icon : "plus", x - 11, y - 11, 22, color || "#2B2E38")}</g>`);
    });
    return out;
  }

  window.renderFigure = function renderFigure(svg, state, cat, prevKeys, animate = true) {
    const list = parts(state, cat);
    const title = svg.querySelector("title");
    svg.innerHTML = list.map(({ key, svg: s }) => {
      const isNew = animate && prevKeys && !prevKeys.has(key) && !key.startsWith("stud-empty") && key !== "stand";
      return `<g data-key="${esc(key)}" class="part${isNew ? " snap" : ""}">${s}</g>`;
    }).join("");
    if (title) svg.prepend(title);
    return new Set(list.map((p) => p.key));
  };
})();
