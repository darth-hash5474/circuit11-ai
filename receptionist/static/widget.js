/* Circuit11 receptionist: a chat box for a small business's website. One script tag, no dependencies.
   <script src=".../widget.js" data-key="rk_..." defer></script> */
(function () {
  var tag = document.currentScript;
  if (!tag || !tag.dataset.key) return;
  var key = tag.dataset.key;
  var api = tag.src.replace(/\/widget\.js(\?.*)?$/, '');
  var conv = null;
  try { conv = sessionStorage.getItem('c11rk-' + key); } catch (e) {}

  function post(path, body) {
    return fetch(api + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      .then(function (r) { return r.json().then(function (d) { d.__status = r.status; return d; }); });
  }

  fetch(api + '/api/public/business?key=' + encodeURIComponent(key)).then(function (r) { return r.ok ? r.json() : null; }).then(function (biz) {
    if (!biz) return;
    var host = document.createElement('div');
    document.body.appendChild(host);
    var root = host.attachShadow({ mode: 'open' });
    root.innerHTML =
      '<style>' +
      ':host{all:initial}*{box-sizing:border-box;font:15px/1.45 system-ui,sans-serif}' +
      '.btn{position:fixed;right:18px;bottom:18px;z-index:2147483000;background:#e6b34a;color:#1a1204;border:0;border-radius:99px;padding:12px 18px;font-weight:700;cursor:pointer;box-shadow:0 4px 16px rgba(0,0,0,.35)}' +
      '.btn:focus-visible,.send:focus-visible,input:focus-visible,textarea:focus-visible,.link:focus-visible,.x:focus-visible{outline:3px solid #7ee0a6;outline-offset:2px}' +
      '.panel{position:fixed;right:18px;bottom:72px;z-index:2147483000;width:min(360px,calc(100vw - 36px));height:min(520px,calc(100vh - 100px));display:none;flex-direction:column;background:#06140e;color:#eaf6ee;border:1px solid #2f7a52;border-radius:14px;box-shadow:0 8px 30px rgba(0,0,0,.45);overflow:hidden}' +
      '.panel.open{display:flex}.head{display:flex;align-items:center;justify-content:space-between;padding:10px 14px;background:#0d2f20;border-bottom:1px solid #1d4a33;font-weight:700}' +
      '.x{background:none;border:0;color:#eaf6ee;font-size:20px;cursor:pointer;padding:2px 8px}' +
      '.log{flex:1;overflow:auto;padding:12px;display:flex;flex-direction:column;gap:8px}' +
      '.m{max-width:85%;padding:8px 12px;border-radius:12px;white-space:pre-wrap;word-wrap:break-word}.bot{background:#11382a;align-self:flex-start}.me{background:#e6b34a;color:#1a1204;align-self:flex-end}' +
      '.row{display:flex;gap:6px;padding:10px;border-top:1px solid #1d4a33}' +
      'input,textarea{flex:1;background:#040d09;color:#eaf6ee;border:1px solid #2f7a52;border-radius:8px;padding:8px;width:100%}' +
      '.send{background:#e6b34a;color:#1a1204;border:0;border-radius:8px;padding:8px 14px;font-weight:700;cursor:pointer}' +
      '.link{background:none;border:0;color:#7ee0a6;text-decoration:underline;cursor:pointer;padding:6px 12px;text-align:left}' +
      '.note{padding:0 12px 6px;color:#a9c9b6;font-size:12px}.form{display:none;flex-direction:column;gap:6px;padding:10px;border-top:1px solid #1d4a33}.form.open{display:flex}' +
      '</style>' +
      '<button class="btn" type="button" aria-expanded="false">Chat with us</button>' +
      '<div class="panel" role="dialog" aria-label="Chat with ' + biz.name.replace(/[<>&"]/g, '') + '"><div class="head"><span class="t"></span><button class="x" type="button" aria-label="Close chat">&times;</button></div>' +
      '<div class="log" role="log" aria-live="polite"></div>' +
      '<div class="note">An AI assistant. It can make mistakes.</div>' +
      '<button class="link" type="button">Leave a message for the team</button>' +
      '<form class="row chat"><input name="m" maxlength="1000" placeholder="Type your question" aria-label="Your question" autocomplete="off"><button class="send">Send</button></form>' +
      '<form class="form lm"><input name="n" maxlength="100" placeholder="Your name" aria-label="Your name" autocomplete="name">' +
      '<input name="c" maxlength="200" required placeholder="Email or phone" aria-label="Email or phone" autocomplete="email">' +
      '<textarea name="t" rows="3" maxlength="2000" required placeholder="Your message" aria-label="Your message"></textarea><button class="send">Send message</button></form></div>';
    var $ = function (s) { return root.querySelector(s); };
    var btn = $('.btn'), panel = $('.panel'), log = $('.log'), chat = $('.chat'), lm = $('.lm');
    $('.t').textContent = biz.name;
    function add(text, who) { var d = document.createElement('div'); d.className = 'm ' + who; d.textContent = text; log.appendChild(d); log.scrollTop = log.scrollHeight; }
    function offer() { lm.classList.add('open'); }
    function toggle(open) { panel.classList.toggle('open', open); btn.setAttribute('aria-expanded', String(open)); if (open) { if (!log.children.length) add(biz.greeting, 'bot'); chat.m.focus(); } else btn.focus(); }
    btn.onclick = function () { toggle(!panel.classList.contains('open')); };
    $('.x').onclick = function () { toggle(false); };
    panel.addEventListener('keydown', function (e) { if (e.key === 'Escape') toggle(false); });
    $('.link').onclick = function () { offer(); lm.n.focus(); };
    chat.onsubmit = function (e) {
      e.preventDefault();
      var m = chat.m.value.trim(); if (!m) return;
      chat.m.value = ''; add(m, 'me');
      post('/api/public/chat', { key: key, message: m, conv: conv }).then(function (d) {
        if (d.conv) { conv = d.conv; try { sessionStorage.setItem('c11rk-' + key, conv); } catch (e) {} }
        add(d.reply || d.error || 'Something went wrong.', 'bot');
        if (d.needs_person) offer();
      }).catch(function () { add('I could not connect. Please try again, or leave a message.', 'bot'); offer(); });
    };
    lm.onsubmit = function (e) {
      e.preventDefault();
      post('/api/public/handoff', { key: key, conv: conv, name: lm.n.value, contact: lm.c.value, message: lm.t.value }).then(function (d) {
        if (d.ok) { add('Thanks! Your message is on its way to the team.', 'bot'); lm.reset(); lm.classList.remove('open'); }
        else add(d.error || 'That did not send. Please check your details.', 'bot');
      }).catch(function () { add('That did not send. Please try again.', 'bot'); });
    };
  }).catch(function () {});
})();
