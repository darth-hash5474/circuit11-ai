// Draws the AI assistant as a humanoid robot, built from the current setup.
// Pure function of state + catalog. Every part carries a data-key; parts whose key is new
// since the last render get the .snap class, so only what you just added animates on.
//
//   job (base)          -> chassis color + glowing chest screen with the job's icon
//   personality         -> expression on the visor
//   skills              -> tool badges orbiting the robot
//   info (knowledge)    -> power/data pack on its back, with a count
//   rules (guardrails)  -> shield badge on the chest
//   connections         -> lights on the display stand
"use strict";

(function () {
  const METAL = "#D9DEE6";
  const METAL_MID = "#AEB6C2";
  const METAL_DARK = "#7C8594";
  const JOINT = "#2B2F3A";
  const VISOR = "#121620";
  const GLOW = "#5BE3FF";
  const ORBIT = [[34, 112], [226, 112], [22, 186], [238, 186], [42, 258], [218, 258]];
  const STUDS = [62, 85, 108, 131, 154, 177, 200];
  const STUD_COLORS = ["#3482F6", "#FBBF24", "#1AAE7A", "#8EC3FF", "#F59E0B", "#0EA5B7", "#59A2FB"];

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function shade(hex, amt) {
    const n = parseInt(hex.slice(1), 16);
    const f = (v) => Math.max(0, Math.min(255, v + amt));
    return "#" + [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((v) => f(v).toString(16).padStart(2, "0")).join("");
  }

  function iconAt(name, x, y, size, color, width = 2) {
    const body = (window.ICONS || {})[name] || "";
    return `<svg x="${x}" y="${y}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" ` +
      `stroke-width="${width}" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`;
  }

  // Visor expressions (eyes + mouth glow). Visor spans x 104-156, y 92-122.
  const FACES = {
    friendly: (g) => `<path d="M112 108 q6 -8 12 0" fill="none" stroke="${g}" stroke-width="3.4" stroke-linecap="round"/>
      <path d="M136 108 q6 -8 12 0" fill="none" stroke="${g}" stroke-width="3.4" stroke-linecap="round"/>
      <path d="M122 116 q8 6 16 0" fill="none" stroke="${g}" stroke-width="2.6" stroke-linecap="round"/>`,
    professional: (g) => `<rect x="111" y="103" width="14" height="4.5" rx="2" fill="${g}"/>
      <rect x="135" y="103" width="14" height="4.5" rx="2" fill="${g}"/>
      <path d="M124 116 h12" stroke="${g}" stroke-width="2.6" stroke-linecap="round"/>`,
    playful: (g) => `<path d="M111 106 h13" stroke="${g}" stroke-width="3.4" stroke-linecap="round"/>
      <circle cx="142" cy="105" r="4.6" fill="${g}"/>
      <path d="M121 114 q4 5 9 1 q5 -4 9 1" fill="none" stroke="${g}" stroke-width="2.6" stroke-linecap="round"/>`,
    concise: (g) => `<rect x="113" y="102" width="9" height="7" rx="2" fill="${g}"/>
      <rect x="138" y="102" width="9" height="7" rx="2" fill="${g}"/>
      <path d="M126 117 h8" stroke="${g}" stroke-width="2.6" stroke-linecap="round"/>`,
  };

  function parts(state, cat) {
    const base = cat.bases.find((b) => b.id === state.base);
    const color = base ? base.color : null;
    const glow = color ? shade(color, 70) : GLOW;
    const out = [];
    const add = (key, svg) => out.push({ key, svg });

    // Display stand; connections light up as colored lights on it
    add("stand", `<ellipse cx="130" cy="302" rx="104" ry="22" class="fig-stand"/>
      <ellipse cx="130" cy="296" rx="104" ry="22" class="fig-stand-top"/>`);
    STUDS.forEach((x, i) => {
      const conn = state.integrations[i];
      const c = STUD_COLORS[i % STUD_COLORS.length];
      add(conn ? `stud:${conn}` : `stud-empty:${i}`, conn
        ? `<g><ellipse cx="${x}" cy="296" rx="8" ry="4.5" fill="${c}" class="fig-light"/><ellipse cx="${x}" cy="295" rx="4" ry="2" fill="#fff" opacity=".55"/></g>`
        : `<ellipse cx="${x}" cy="296" rx="8" ry="4.5" class="fig-stud-empty"/>`);
    });
    const name = (state.name || "").trim();
    add(`plate:${name}`, `<g><rect x="78" y="312" width="104" height="22" rx="6" class="fig-plate"/>
      <text x="130" y="327.5" text-anchor="middle" class="fig-plate-text">${esc(name.slice(0, 16) || "Your assistant")}</text></g>`);

    if (!base && !state.personality) {
      add("ghost", `<g class="fig-ghost">
        <path d="M130 52 v14"/><circle cx="130" cy="48" r="5"/>
        <rect x="100" y="68" width="60" height="62" rx="16"/><rect x="88" y="142" width="84" height="84" rx="14"/>
        <rect x="104" y="232" width="22" height="56" rx="7"/><rect x="134" y="232" width="22" height="56" rx="7"/>
        <rect x="62" y="150" width="20" height="66" rx="9"/><rect x="178" y="150" width="20" height="66" rx="9"/>
        <text x="130" y="194" text-anchor="middle">?</text></g>`);
      return out;
    }

    // Power/data pack on its back (info): peeks out above the shoulders, count badge on top
    const k = state.knowledge.length;
    if (k) {
      add(`pack:${Math.min(k, 9)}`, `<g><rect x="94" y="128" width="72" height="40" rx="9" fill="${METAL_DARK}"/>
        <rect x="100" y="132" width="10" height="10" rx="3" fill="#3BE08A"/><rect x="150" y="132" width="10" height="10" rx="3" fill="#3BE08A"/></g>`);
    }

    // Legs: thigh, knee joint, shin, boot
    add("legs", `<g>
      <rect x="104" y="222" width="52" height="14" rx="5" fill="${JOINT}"/>
      <rect x="106" y="234" width="20" height="24" rx="6" fill="${METAL_MID}"/><rect x="134" y="234" width="20" height="24" rx="6" fill="${METAL_MID}"/>
      <circle cx="116" cy="260" r="6" fill="${JOINT}"/><circle cx="144" cy="260" r="6" fill="${JOINT}"/>
      <rect x="107" y="262" width="18" height="20" rx="5" fill="${METAL}"/><rect x="135" y="262" width="18" height="20" rx="5" fill="${METAL}"/>
      <rect x="100" y="280" width="28" height="12" rx="5" fill="${METAL_DARK}"/><rect x="132" y="280" width="28" height="12" rx="5" fill="${METAL_DARK}"/></g>`);

    // Chassis + arms in the job's color (or a ghost outline before a job is chosen)
    if (color) {
      const dark = shade(color, -40);
      add(`torso:${state.base}`, `<g>
        <circle cx="80" cy="156" r="13" fill="${dark}"/><circle cx="180" cy="156" r="13" fill="${dark}"/>
        <rect x="70" y="164" width="18" height="30" rx="8" fill="${METAL_MID}"/><rect x="172" y="164" width="18" height="30" rx="8" fill="${METAL_MID}"/>
        <circle cx="79" cy="198" r="6" fill="${JOINT}"/><circle cx="181" cy="198" r="6" fill="${JOINT}"/>
        <rect x="71" y="200" width="16" height="24" rx="7" fill="${METAL}"/><rect x="173" y="200" width="16" height="24" rx="7" fill="${METAL}"/>
        <path d="M70 226 a9 9 0 1 0 18 0" fill="none" stroke="${JOINT}" stroke-width="5" stroke-linecap="round"/>
        <path d="M172 226 a9 9 0 1 0 18 0" fill="none" stroke="${JOINT}" stroke-width="5" stroke-linecap="round"/>
        <rect x="88" y="142" width="84" height="84" rx="16" fill="${color}"/>
        <rect x="88" y="142" width="84" height="14" rx="7" fill="${shade(color, 30)}"/>
        <rect x="102" y="162" width="56" height="40" rx="8" fill="${VISOR}"/>
        ${iconAt(base.emblem, 118, 170, 24, glow, 2.2)}
        <circle cx="114" cy="214" r="3" fill="${glow}" class="fig-led"/><circle cx="124" cy="214" r="3" fill="${glow}" class="fig-led d2"/>
        <circle cx="134" cy="214" r="3" fill="${METAL}"/><circle cx="144" cy="214" r="3" fill="${METAL}"/></g>`);
    } else {
      add("torso-ghost", `<g class="fig-ghost"><rect x="88" y="142" width="84" height="84" rx="16"/></g>`);
    }

    // Rules: shield badge on the chest, brighter with each extra rule
    const extra = Math.max(0, state.guardrails.length - 2);
    add(`shield:${extra}`, `<g><path d="M160 150l9 3.5v6.4c0 5.4-3.8 9.7-9 11.1-5.2-1.4-9-5.7-9-11.1v-6.4z"
      fill="${extra ? "#1AAE7A" : "#C9CED8"}" stroke="#fff" stroke-width="2"/>
      ${extra ? `<text x="160" y="166" text-anchor="middle" class="fig-shield-text">${extra}</text>` : ""}</g>`);

    // Neck, head, ear bolts, antenna with a blinking tip
    add("head", `<g>
      <rect x="118" y="128" width="24" height="6" rx="3" fill="${METAL_DARK}"/><rect x="121" y="134" width="18" height="8" rx="3" fill="${JOINT}"/>
      <path d="M130 66 V52" stroke="${METAL_DARK}" stroke-width="3" stroke-linecap="round"/>
      <circle cx="130" cy="48" r="5.5" fill="${color || METAL_MID}" class="fig-antenna"/>
      <rect x="92" y="94" width="10" height="20" rx="4" fill="${METAL_DARK}"/><rect x="158" y="94" width="10" height="20" rx="4" fill="${METAL_DARK}"/>
      <rect x="99" y="66" width="62" height="64" rx="18" fill="${METAL}"/>
      <rect x="99" y="66" width="62" height="12" rx="6" fill="#fff" opacity=".45"/>
      <rect x="104" y="92" width="52" height="30" rx="12" fill="${VISOR}"/></g>`);
    add(`face:${state.personality || "none"}`, state.personality && FACES[state.personality]
      ? `<g class="fig-face">${FACES[state.personality](glow)}</g>`
      : `<text x="130" y="114" text-anchor="middle" class="fig-face-q" fill="${glow}">?</text>`);

    if (k) {
      add(`packbadge:${Math.min(k, 9)}`, `<g><circle cx="196" cy="138" r="13" class="fig-badge"/>
        <text x="196" y="143" text-anchor="middle" class="fig-badge-text">${k}</text></g>`);
    }

    // Skills orbit the robot as tool badges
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
