// Runs inside a youtube.com page in a real browser (the built-in browser on an
// operator's machine). For each Short it opens /shorts/<id> in a same-origin
// iframe, seeks through it and plays it at 3x, recording: hook frames (0-3 s every 0.5 s) plus 9
// frames spread over the rest, a per-frame visual-change series (cuts), an
// audio loudness/brightness series, and the auto-caption transcript. Results
// are downloaded as one JSON file per batch for `media-watch import`.
// Nothing here stores the video itself.
(() => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const W = 270, H = 480, SW = 16, SH = 28;

  async function waitFor(fn, ms, step = 250) {
    const end = Date.now() + ms;
    while (Date.now() < end) { const v = fn(); if (v) return v; await sleep(step); }
    return null;
  }

  async function transcript(win, doc) {
    try {
      const mp = doc.querySelector('#shorts-player') || doc.querySelector('.html5-video-player');
      if (!mp) return null;
      try { mp.loadModule && mp.loadModule('captions'); } catch (e) {}
      try { mp.toggleSubtitlesOn ? mp.toggleSubtitlesOn() : mp.toggleSubtitles(); } catch (e) {}
      const url = await waitFor(() => {
        const u = win.performance.getEntriesByType('resource').map((e) => e.name).filter((n) => n.includes('/api/timedtext'));
        return u.length ? u[u.length - 1] : null;
      }, 6000);
      if (!url) return null;
      const u = new URL(url); u.searchParams.set('fmt', 'json3');
      const j = await (await fetch(u)).json();
      const ev = (j.events || []).filter((e) => e.segs).map((e) => ({
        t: (e.tStartMs || 0) / 1000, d: (e.dDurationMs || 0) / 1000,
        text: e.segs.map((s) => s.utf8).join('').replace(/\n/g, ' ').trim(),
      })).filter((e) => e.text);
      return { lang: u.searchParams.get('lang'), kind: u.searchParams.get('kind') || 'manual', events: ev };
    } catch (e) { return { error: String(e) }; }
  }

  async function captureOne(id, slot) {
    const f = document.createElement('iframe');
    f.style.cssText = `position:fixed;top:0;left:${slot * 200}px;width:420px;height:760px;z-index:99999;background:#000`;
    // Sandboxed without allow-top-navigation: the Shorts player must not navigate the driving page away.
    f.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-presentation');
    f.src = `/shorts/${id}`;
    document.body.appendChild(f);
    const out = { id, ok: false, captured_at: new Date().toISOString() };
    try {
      const v = await waitFor(() => {
        const d = f.contentDocument; if (!d) return null;
        return [...d.querySelectorAll('video')].find((x) => x.duration > 0 && x.videoWidth > 0);
      }, 20000);
      const win = f.contentWindow, doc = f.contentDocument;
      const pr = win.ytInitialPlayerResponse || {};
      const vd = pr.videoDetails || {};
      out.meta = { videoId: vd.videoId, title: vd.title, author: vd.author, lengthSeconds: +vd.lengthSeconds || null,
                   status: (pr.playabilityStatus || {}).status };
      if (!v) { out.error = 'no playable video'; return out; }
      if (vd.videoId && vd.videoId !== id) { out.error = 'redirected to ' + vd.videoId; return out; }
      v.pause(); v.loop = false; v.volume = 0.02; v.muted = false;
      const dur = v.duration; out.duration = dur; out.width = v.videoWidth; out.height = v.videoHeight;
      out.transcript = await transcript(win, doc);
      const targets = [0, 0.5, 1, 1.5, 2, 2.5, 3];
      const rest = Math.max(0, dur - 3.2);
      for (let i = 1; i <= 9; i++) targets.push(+(3 + (rest * i) / 10).toFixed(2));
      const grid = (x) => (x <= 3 ? Math.round(x * 4) / 4 : Math.round(x * 2) / 2);
      const want = new Set(targets.map(grid));
      const frames = [];
      const big = document.createElement('canvas'); big.width = W; big.height = H;
      const bg = big.getContext('2d');
      const sm = document.createElement('canvas'); sm.width = SW; sm.height = SH;
      const sg = sm.getContext('2d', { willReadFrequently: true });
      const seek = (t) => new Promise((r) => { const to = setTimeout(r, 5000); v.addEventListener('seeked', () => { clearTimeout(to); r(); }, { once: true }); v.currentTime = t; });
      // Phase A: step through the video (every 0.25 s for the first 3 s, then 0.5 s); seeking gives exact
      // times, unlike playback callbacks, which the browser throttles.
      let prev = null; const vis = [];
      for (let t = 0; t < dur - 0.05; t += t < 3 ? 0.25 : 0.5) {
        await seek(t);
        sg.drawImage(v, 0, 0, SW, SH);
        const px = sg.getImageData(0, 0, SW, SH).data; const g = new Uint8Array(SW * SH);
        for (let i = 0; i < g.length; i++) g[i] = (px[i * 4] * 3 + px[i * 4 + 1] * 6 + px[i * 4 + 2]) / 10;
        let diff = 0; if (prev) { for (let i = 0; i < g.length; i++) diff += Math.abs(g[i] - prev[i]); diff /= g.length; }
        prev = g; vis.push([+t.toFixed(2), +diff.toFixed(2)]);
        if (want.has(+t.toFixed(2))) { bg.drawImage(v, 0, 0, W, H); frames.push({ t: +t.toFixed(2), jpeg: big.toDataURL('image/jpeg', 0.72) }); }
      }
      // Phase B: play at 3x and listen (loudness, brightness, noisiness).
      const ac = new AudioContext();
      let an = null; const aud = [];
      await seek(0);
      v.playbackRate = 3;
      await v.play();
      try {
        const s = v.captureStream();
        if (s.getAudioTracks().length) {
          const src = ac.createMediaStreamSource(s); an = ac.createAnalyser(); an.fftSize = 2048; src.connect(an);
        }
      } catch (e) { out.audio_error = String(e); }
      const tbuf = new Float32Array(2048), fbuf = new Float32Array(1024);
      let audTimer;
      await new Promise((resolve) => {
        const hard = setTimeout(resolve, (dur / 3 + 15) * 1000); let last = -1;
        audTimer = setInterval(() => {
          const ct = v.currentTime;
          if (v.ended || ct >= dur - 0.1 || ct + 0.5 < last) { clearTimeout(hard); return resolve(); }
          last = ct;
          if (!an) return;
          an.getFloatTimeDomainData(tbuf); let q = 0, zc = 0;
          for (let i = 0; i < tbuf.length; i++) { q += tbuf[i] * tbuf[i]; if (i && (tbuf[i] >= 0) !== (tbuf[i - 1] >= 0)) zc++; }
          an.getFloatFrequencyData(fbuf); let num = 0, den = 0, lsum = 0, asum = 0, n = 0;
          for (let i = 1; i < fbuf.length; i++) { const p = Math.pow(10, fbuf[i] / 10); num += i * p; den += p; if (p > 0) { lsum += Math.log(p); asum += p; n++; } }
          const flat = n && asum > 0 ? Math.exp(lsum / n) / (asum / n) : 0;
          aud.push([+ct.toFixed(2), +Math.sqrt(q / tbuf.length).toFixed(4), +(den ? (num / den) * (ac.sampleRate / 2048) : 0).toFixed(0), +flat.toFixed(4), zc]);
        }, 50);
      });
      clearInterval(audTimer); v.pause(); ac.close();
      out.frames = frames; out.visual = vis; out.audio = aud;
      out.audio_cols = ['t', 'rms', 'centroid_hz', 'flatness', 'zero_crossings'];
      out.ok = frames.length >= 8 && vis.length > 10;
    } catch (e) { out.error = String(e); }
    finally { f.remove(); }
    return out;
  }

  function download(name, blob) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name; document.body.appendChild(a); a.click(); a.remove();
  }

  // Browsers only allow a page to start downloads close to a user (or automation) action, so finished
  // batches wait until __watchSave() is called from the driving tool, then __watchForget(names) once
  // the files are confirmed on disk. Batches (and finished ids) are kept in IndexedDB so a page reload
  // or crash loses nothing.
  const idb = () => new Promise((res, rej) => {
    const r = indexedDB.open('watch', 1);
    r.onupgradeneeded = () => { r.result.createObjectStore('batches'); r.result.createObjectStore('done'); };
    r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error);
  });
  const tx = async (store, mode, fn) => {
    const db = await idb();
    return new Promise((res, rej) => {
      const t = db.transaction(store, mode); const out = fn(t.objectStore(store));
      t.oncomplete = () => res(out && 'result' in out ? out.result : undefined); t.onerror = () => rej(t.error);
    });
  };
  window.__watchDB = { tx };
  window.__watchSave = async () => {
    const names = (await tx('batches', 'readonly', (s) => s.getAllKeys())) || [];
    for (const n of names) { const text = await tx('batches', 'readonly', (s) => s.get(n)); download(n, new Blob([text], { type: 'application/json' })); }
    return names;
  };
  window.__watchForget = async (names) => { await tx('batches', 'readwrite', (s) => { for (const n of names) s.delete(n); }); return names.length; };
  window.__watchDone = async () => (await tx('done', 'readonly', (s) => s.getAllKeys())) || [];

  window.__watch = window.__watch || { done: [], failed: [], running: false, log: [] };
  window.__watchRun = async function (ids, { batch = 10, workers = 2, prefix = 'watch' } = {}) {
    const st = window.__watch; if (st.running) return 'already running';
    st.running = true; st.stop = false; st.held = 0; st.total = ids.length; st.started = Date.now();
    const seen = new Set(await window.__watchDone()); const queue = ids.filter((i) => !seen.has(i)); st.total = queue.length; let pending = []; let n = 0;
    const flush = () => {
      if (!pending.length) return;
      n++;
      const name = `${prefix}-${String(n).padStart(3, '0')}-${Date.now()}.json`;
      const text = JSON.stringify({ v: 1, videos: pending }); const ids = pending.map((r) => r.id);
      st.held++; pending = [];
      tx('batches', 'readwrite', (s) => s.put(text, name))
        .then(() => tx('done', 'readwrite', (s) => { for (const i of ids) s.put(1, i); }))
        .catch((e) => st.log.push(['idb', String(e)]));
    };
    await Promise.all(Array.from({ length: workers }, async (_, slot) => {
      while (queue.length && !st.stop) {
        const id = queue.shift();
        const r = await captureOne(id, slot);
        (r.ok ? st.done : st.failed).push(id); if (!r.ok) st.log.push([id, r.error]);
        pending.push(r); if (pending.length >= batch) flush();
      }
    }));
    flush(); st.running = false; st.finished = Date.now(); return 'finished';
  };
  window.__watchStatus = () => { const s = window.__watch; return { running: s.running, total: s.total, done: s.done.length, failed: s.failed.length, mins: s.started ? +((Date.now() - s.started) / 60000).toFixed(1) : 0, log: s.log.slice(-5), batches_made: s.held || 0 }; };
  return 'capture ready';
})();
