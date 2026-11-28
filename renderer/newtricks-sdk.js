/* NewTricks SDK: loaded by a plugin's own screens (ui/*.html) as <script src="/api/plugins/sdk.js">.
   A plugin screen runs in a sandbox with no network and no access to Echo. It can only ask its host (the Mac library page or
   the tablet) for these few things, by message. The host decides what is allowed and answers. */
(function () {
  const pending = new Map(); let n = 0;
  function ask(op, data) {
    return new Promise((resolve, reject) => {
      const id = ++n; pending.set(id, { resolve, reject });
      const msg = { newtricks: 1, id, op, ...data };
      if (parent !== window) parent.postMessage(msg, '*');                       // the Mac: the library page hosts this frame
      else if (window.NTHost) window.NTHost.post(JSON.stringify(msg));           // the tablet: the app's web view hosts this page
      setTimeout(() => { if (pending.delete(id)) reject(new Error('Echo did not answer in time.')); }, (op === 'ask' || op === 'ask.full' || op === 'image.pick') ? 240000 : 40000);
    });
  }
  function reply(m) { if (!m || m.newtricks !== 1 || !pending.has(m.id)) return; const p = pending.get(m.id); pending.delete(m.id); m.error ? p.reject(new Error(m.error)) : p.resolve(m.value); }
  addEventListener('message', (e) => reply(e.data));
  window.__ntReply = (json) => { try { reply(JSON.parse(json)); } catch (e) { /* ignore */ } };   // the tablet app answers through here
  window.newtricks = {
    call: (tool, args) => ask('call', { tool, args: args || {} }),          // one of this plugin's own tools → its text result
    store: { all: () => ask('store.all', {}), get: (key) => ask('store.get', { key }), put: (key, value) => ask('store.put', { key, value }) },   // this plugin's private saved data
    secret: { set: (name, value) => ask('secret.set', { name, value }), clear: (name) => ask('secret.clear', { name }), has: (name) => ask('secret.has', { name }) },   // credentials: set and clear only, never read back
    tower: () => ask('tower', {}),                                          // {online, name, reason}
    settings: () => ask('settings', {}),                                    // open the Mac's Full Disk Access page (only for a plugin that declared it needs it)
    save: (name, data, kind) => ask('save', { name, data, kind: kind || 'text' }),   // keep something the person made: {saved: 'Documents/Echo Creations/...'} or {error} (the Mac only)
    speak: (text) => ask('speak', { text }),                                // Echo reads this aloud (an answer he just gave a screen); false if he cannot right now
    say: (text) => ask('say', { text }),                                    // tell Echo something as if typed (only what the plugin's card allows); no reply is waited for
    ask: (text, opts) => ask('ask', { text, images: (opts && opts.images) || [] }),   // ask Echo (optionally with pictures: base64 JPEGs from image.pick) → his reply
    askFull: (text, opts) => ask('ask.full', { text, images: (opts && opts.images) || [] }),   // like ask, but also returns the web sources Echo used: {text, sources: [{title, url}]}
    image: { pick: () => ask('image.pick', {}) },                           // the person chooses a picture: {name, b64 (JPEG, sized for Echo), preview (small data URL)} or null if they cancel
    app: { open: (target) => ask('app.open', { target }) },                 // go to one of the app's own screens (only 'show_echo' = the live camera)                                    // ask Echo something (as the owner, typed) → Echo's reply text
    open: (url) => ask('open', { url }),                                    // open a web link in the normal browser (host asks first)
    theme: () => ask('theme', {}),
    // a store stock check: only for a plugin whose manifest lists the number, and only a store on Echo Link's approved list. plan → show the owner the exact words → start (he approved) → status → end.
    phone: { plan: (number, items) => ask('phone.plan', { number, items }), start: (id) => ask('phone.start', { id }), status: (id) => ask('phone.status', { id }), end: (id) => ask('phone.end', { id }) },
  };
  document.documentElement.dataset.newtricks = 'ready';
})();
