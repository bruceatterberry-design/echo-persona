/* NewTricks host: the page (or tablet view) that shows a plugin's own screen in a sandboxed frame and answers its requests.
   The tablet implements this same message protocol on its side; everything the screen looks like comes from the plugin. */
(function () {
  const api = async (path, method, body) => {
    const r = await fetch(path, { method: method || 'GET', headers: { 'x-echo-admin': '1', 'content-type': 'application/json' }, body: body ? JSON.stringify(body) : undefined });
    if (!r.ok) { let m = ''; try { m = (await r.json()).detail; } catch (e) {} throw new Error(m || 'That did not go through.'); }
    return r.json();
  };
  // Ask Echo as a "phone" client (typed, as the owner): this never silences Echo's own window the way a second window would.
  // The person picks a picture: done in THIS page (the plugin's frame can't open files), sized for Echo (longest side 1280 px, JPEG).
  function pickImage() {
    return new Promise((resolve, reject) => {
      const inp = document.createElement('input'); inp.type = 'file'; inp.accept = 'image/*'; inp.style.display = 'none'; document.body.append(inp);
      let done = false; const finish = (v, err) => { if (done) return; done = true; inp.remove(); err ? reject(err) : resolve(v); };
      inp.onchange = () => {
        const f = inp.files && inp.files[0]; if (!f) return finish(null);
        if (!/^image\//.test(f.type) || f.size > 40e6) return finish(null, new Error('That file is not a picture, or it is too big.'));
        const url = URL.createObjectURL(f), img = new Image();
        img.onload = () => {
          const scale = (side) => Math.min(1, side / Math.max(img.width, img.height)), draw = (side, q) => { const c = document.createElement('canvas'), k = scale(side);
            c.width = Math.max(1, Math.round(img.width * k)); c.height = Math.max(1, Math.round(img.height * k)); c.getContext('2d').drawImage(img, 0, 0, c.width, c.height); return c.toDataURL('image/jpeg', q); };
          let big = draw(1280, 0.82); if (big.length > 1.6e6) big = draw(1024, 0.7);
          const prev = draw(640, 0.7); URL.revokeObjectURL(url);
          finish({ name: f.name.slice(0, 80), b64: big.split(',')[1], preview: prev });
        };
        img.onerror = () => { URL.revokeObjectURL(url); finish(null, new Error('I could not open that picture.')); };
        img.src = url;
      };
      inp.addEventListener('cancel', () => finish(null)); inp.click();
    });
  }
  function askEcho(text, images, full) {
    return new Promise((resolve, reject) => {
      const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws?client=phone&user=owner');
      const t = setTimeout(() => { ws.close(); reject(new Error('Echo took too long to answer.')); }, 230000); let sources = [];
      ws.onopen = () => setTimeout(() => ws.send(JSON.stringify(images && images.length ? { text, images, camera: 'file' } : { text })), 400);
      ws.onmessage = (m) => { let d; try { d = JSON.parse(m.data); } catch (e) { return; } if (d.type === 'sources' && Array.isArray(d.sources)) sources = d.sources.filter(x => x && typeof x.url === 'string').slice(0, 12).map(x => ({ title: String(x.title || x.url).slice(0, 200), url: x.url })); if (d.type === 'reply') { clearTimeout(t); ws.close(); resolve(full ? { text: d.text || '', sources } : (d.text || '')); } else if (d.type === 'error') { clearTimeout(t); ws.close(); reject(new Error(d.message || 'Echo could not answer that.')); } };
      ws.onerror = () => { clearTimeout(t); reject(new Error('Echo is not reachable right now.')); };
    });
  }
  function mount(container, plugin, hooks, screen) {
    hooks = hooks || {};
    const f = document.createElement('iframe');
    f.setAttribute('sandbox', 'allow-scripts');               // opaque origin: the screen can't reach Echo's pages
    f.setAttribute('title', plugin.name);
    f.style.cssText = 'border:0;width:100%;height:100%;display:block;background:transparent';
    f.src = `/api/plugins/${encodeURIComponent(plugin.id)}/ui/${plugin.ui_entry.replace(/^ui\//, '')}` + (screen ? '#screen=' + String(screen).split('&').map((x, i) => i ? x.split('=').map(encodeURIComponent).join('=') : encodeURIComponent(x)).join('&') : '');   // "sim&model=birthday": a screen and one thing to open on it
    async function onMsg(e) {
      if (e.source !== f.contentWindow || !e.data || e.data.newtricks !== 1) return;
      const { id, op } = e.data; let value, error;
      try {
        if (op === 'call') value = (await api(`/api/plugins/${plugin.id}/call`, 'POST', { tool: String(e.data.tool), args: e.data.args || {} })).result;
        else if (op === 'store.all') value = await api(`/api/plugins/${plugin.id}/store`);
        else if (op === 'store.get') value = (await api(`/api/plugins/${plugin.id}/store`))[String(e.data.key)] ?? null;
        else if (op === 'store.put') { await api(`/api/plugins/${plugin.id}/store/${encodeURIComponent(String(e.data.key))}`, 'PUT', { value: e.data.value }); value = true; }
        else if (op === 'secret.set') { await api(`/api/plugins/${plugin.id}/secret/${encodeURIComponent(String(e.data.name))}`, 'PUT', { value: String(e.data.value) }); value = true; }
        else if (op === 'secret.clear') { await api(`/api/plugins/${plugin.id}/secret/${encodeURIComponent(String(e.data.name))}`, 'DELETE'); value = true; }
        else if (op === 'secret.has') value = ((await api(`/api/plugins/${plugin.id}/secrets`)).set || []).includes(String(e.data.name));
        else if (op === 'tower') value = await api('/api/tower');
        else if (op === 'say') { await api(`/api/plugins/${plugin.id}/say`, 'POST', { text: String(e.data.text).slice(0, 500) }); value = true; }
        else if (op === 'speak') { try { await api(`/api/plugins/${plugin.id}/speak`, 'POST', { text: String(e.data.text).slice(0, 2500) }); value = true; } catch (err2) { value = false; } }     // Echo's window reads it aloud
        else if (op === 'settings') { try { await api(`/api/plugins/${plugin.id}/open-settings`, 'POST', {}); value = true; } catch (err2) { value = false; } }     // the Mac's Full Disk Access page, for a plugin that reads Messages
        else if (op === 'save') { try { value = await api(`/api/plugins/${plugin.id}/save`, 'POST', { name: String(e.data.name).slice(0, 80), kind: e.data.kind === 'png' ? 'png' : 'text', data: String(e.data.data).slice(0, 12000000) }); } catch (err2) { value = { error: err2.message || 'Could not save.' }; } }     // into Documents/Echo Creations on this Mac
        else if (op === 'phone.plan') value = await api(`/api/plugins/${plugin.id}/phone/plan`, 'POST', { number: String(e.data.number), items: Array.isArray(e.data.items) ? e.data.items.slice(0, 12) : [] });
        else if (op === 'phone.start') value = await api(`/api/plugins/${plugin.id}/phone/${encodeURIComponent(String(e.data.id))}/start`, 'POST', {});
        else if (op === 'phone.status') value = await api(`/api/plugins/${plugin.id}/phone/${encodeURIComponent(String(e.data.id))}`);
        else if (op === 'phone.end') value = await api(`/api/plugins/${plugin.id}/phone/${encodeURIComponent(String(e.data.id))}/end`, 'POST', {});
        else if (op === 'ask') value = await askEcho(String(e.data.text).slice(0, 1500), Array.isArray(e.data.images) ? e.data.images.filter(x => typeof x === 'string').slice(0, 3) : []);
        else if (op === 'ask.full') value = await askEcho(String(e.data.text).slice(0, 4000), Array.isArray(e.data.images) ? e.data.images.filter(x => typeof x === 'string').slice(0, 3) : [], true);
        else if (op === 'image.pick') value = await pickImage();
        else if (op === 'app.open') value = false;      // the Mac has no live camera screen
        else if (op === 'open') { const u = String(e.data.url); if (/^https:\/\//.test(u) && (!hooks.confirmOpen || hooks.confirmOpen(u))) { window.open(u, '_blank', 'noopener'); value = true; } else value = false; }
        else if (op === 'theme') value = { dark: matchMedia('(prefers-color-scheme: dark)').matches };
        else throw new Error('Unknown request.');
      } catch (err) { error = err.message || 'Failed.'; }
      f.contentWindow.postMessage({ newtricks: 1, id, value, error }, '*');
    }
    addEventListener('message', onMsg);
    container.replaceChildren(f);
    return () => { removeEventListener('message', onMsg); f.remove(); };
  }
  window.NewTricksHost = { mount, api };
})();
