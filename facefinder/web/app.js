/* Who's this?  —  front-end logic.  designed & built by MR_hooosh
   No framework, no build step, no network calls. */
'use strict';

const $  = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));
const ICO = (name) => `<svg class="ico"><use href="#i-${name}"/></svg>`;

const state = {
  queryId: null,
  selectedFaces: [0],
  results: [],
  chosen: new Set(),
  lightbox: -1,
  polling: null,
  sheetPoll: null,
  mode: 'any',
  exportPoll: null,
  queue: [],
  indexedRoots: [],
  wasIndexing: false,
  lastRes: null,        // the latest server result, before view options
  deselected: new Set(),// photo ids the user unticked
  sort: 'match',        // match | sharp | time
  hideBursts: false,
  personId: null,       // set while viewing one person's photos
  peopleSel: new Set(), // people ticked for merging
};
try {   // remember view preferences between visits (per browser, optional)
  state.sort = localStorage.getItem('ff.sort') || 'match';
  state.hideBursts = localStorage.getItem('ff.bursts') === '1';
} catch (e) { /* private mode: defaults */ }

/* neural "thinking" widgets + face scanner --------------------------------- */
const nets = {};
let scan = null;
window.addEventListener('DOMContentLoaded', () => {
  nets.think   = new NeuralNet('#thinkNet',   { hubs: 5, signals: 18 });
  nets.index   = new NeuralNet('#indexNet',   { hubs: 6, signals: 20 });
  nets.cluster = new NeuralNet('#clusterNet', { hubs: 4, signals: 12, density: .8, labels: false });
  $('#clusterNet').classList.add('small');
  scan = new FaceScan('#scanStage');
  loadLibraryMap();
});

/** Shape the fields around the real library: one hub per indexed folder. */
async function loadLibraryMap() {
  try {
    const map = await api('/api/library/map');
    if (!map.folders || !map.folders.length) return;
    state.library = map;
    nets.think?.setLibrary(map.folders);
    nets.index?.setLibrary(map.folders);
  } catch (e) { /* nothing indexed yet */ }
}

/* rotating status lines while the model works ------------------------------ */
let thinkTimer = null;
let feedTimer = null;
function startThinking(lines, every = 1500) {
  const box = $('#thinking');
  box.classList.remove('hidden');
  nets.think?.start(true);
  let i = 0;
  $('#thinkText').textContent = lines[0];
  clearInterval(thinkTimer);
  thinkTimer = setInterval(() => {
    i = (i + 1) % lines.length;
    $('#thinkText').textContent = lines[i];
  }, every);
}

/** Walk the real library while the field sweeps.
 *
 * Every folder, filename and count below comes from the actual index — the
 * field lights up the folder it is reading and the counter lands on the true
 * number of faces compared. Nothing here is invented filler.
 */
function startFeed(totalFaces, durationMs) {
  const folders = state.library?.folders || [];
  clearInterval(feedTimer);
  if (!folders.length) return;

  const t0 = performance.now();
  const hubs = Math.max(1, nets.think?.hubCountDrawn || 1);
  let fi = 0, si = 0, hi = 0;
  const tick = () => {
    const f = folders[fi % folders.length];
    const name = (f.samples && f.samples.length)
      ? f.samples[si % f.samples.length] : '';
    $('#feedPath').innerHTML = `reading <b>${f.name}</b>/${name}`;

    const done = Math.min(1, (performance.now() - t0) / durationMs);
    const seen = Math.round(totalFaces * done);
    $('#feedCount').innerHTML =
      `<span class="feed-count">${fmt(seen)}</span> / ${fmt(totalFaces)} face signatures compared`;

    // Step hub by hub so every shard of the library lights up in turn.
    nets.think?.activate(hi % hubs, 'scanning…');
    hi++; si++;
    if (si % 3 === 0) fi++;
  };
  tick();
  feedTimer = setInterval(tick, 260);
}

function stopFeed(res) {
  clearInterval(feedTimer);
  if (!res) { $('#feedPath').textContent = ''; $('#feedCount').textContent = ''; return; }
  $('#feedCount').innerHTML =
    `<span class="feed-count">${fmt(res.searched_faces)}</span> face signatures compared · ` +
    `${fmt(res.total_matches)} matched`;
  const hits = res.by_folder || [];
  $('#feedPath').innerHTML = hits.length
    ? `found in <b>${hits.map((h) => baseName(h.folder)).slice(0, 3).join('</b>, <b>')}</b>`
    : 'no folder contained this person';
  nets.think?.markMatches(hits);
}
/** Resolves once the panel is actually gone, so results never render on top
 *  of a still-visible "thinking" stage. */
async function stopThinking() {
  clearInterval(thinkTimer);
  if ($('#thinking').classList.contains('hidden')) return;
  nets.think?.complete();
  await new Promise((r) => setTimeout(r, 520));
  $('#thinking').classList.add('hidden');
  nets.think?.stop();
}

/* ───────────────────────────────────────────────────────────── helpers */
function toast(msg, isErr = false, ms = 3400) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.toggle('err', isErr);
  t.classList.remove('hidden');
  clearTimeout(t._t);
  t._t = setTimeout(() => t.classList.add('hidden'), ms);
}

async function api(url, opts = {}) {
  const r = await fetch(url, opts);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch (e) {}
    throw new Error(msg);
  }
  return r.json();
}

const fmt = (n) => (n ?? 0).toLocaleString();

/** Last path component, for either separator — Windows paths use backslashes. */
const baseName = (p) => String(p || '').replace(/[\\/]+$/, '').split(/[\\/]/).pop() || p;

/* ───────────────────────────────────────────────────────────────── tabs */
$$('.tab').forEach((b) => b.addEventListener('click', () => {
  $$('.tab').forEach((x) => { x.classList.remove('active'); x.setAttribute('aria-selected', 'false'); });
  b.classList.add('active');
  b.setAttribute('aria-selected', 'true');
  $$('.view').forEach((v) => v.classList.remove('active'));
  $('#view-' + b.dataset.view).classList.add('active');
  if (b.dataset.view === 'people') loadPeople();
  if (b.dataset.view === 'library') refreshStats();
}));

/* ─────────────────────────────────────────────────────────────── status */
async function refreshStats() {
  try {
    const s = await api('/api/stats');
    const dot = $('#status .dot');
    dot.className = 'dot' + (s.model_error ? ' err' : !s.model_ready ? ' loading'
                             : s.gpu_fallback ? ' warn' : '');
    $('#statusText').textContent = s.model_error
      ? 'model error'
      : !s.model_ready ? 'waking the network…'
      : `${fmt(s.photos)} photos · ${fmt(s.faces)} faces${s.provider ? ' · ' + s.provider : ''}` +
        (s.gpu_fallback ? ' (GPU off — click)' : '') +
        (s.watch && s.watch.enabled ? ' · watching' : '');
    $('#status').title = s.gpu_fallback
      ? 'The graphics card could not be used, so the app runs on the CPU (slower). ' +
        'Click for the system check.\n\n' + s.gpu_fallback
      : '';
    $('#status').classList.toggle('clickable', !!s.gpu_fallback || !!s.model_error);
    if (s.watch) $('#watchToggle').checked = !!s.watch.enabled;

    $('#statGrid').innerHTML = [
      ['photos indexed', fmt(s.photos)],
      ['faces found', fmt(s.faces)],
      ['photos with a face', fmt(s.photos_with_faces)],
      ['people grouped', fmt(s.people)],
    ].map(([k, v]) => `<div class="stat"><div class="v">${v}</div><div class="k">${k}</div></div>`).join('');

    // Show folders already in the index so re-running is obvious, not a guess.
    const roots = (s.roots || '').split('\n').filter(Boolean);
    if (roots.length && !state.rootsLoaded) {
      state.rootsLoaded = true;
      state.indexedRoots = roots;
      for (const r of roots) addFolder(r);
    }
  } catch (e) { /* server still booting */ }
}
refreshStats();
setInterval(refreshStats, 5000);

/* ─────────────────────────────────────────────────────────────── upload */
const dz = $('#dropzone');
const fileInput = $('#fileInput');

dz.addEventListener('click', (e) => { if (e.target.tagName !== 'BUTTON') fileInput.click(); });
dz.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fileInput.click(); }
});
$('#browseBtn').addEventListener('click', (e) => { e.stopPropagation(); fileInput.click(); });
fileInput.addEventListener('change', () => { if (fileInput.files.length) runSearch(fileInput.files); });

['dragenter', 'dragover'].forEach((ev) => dz.addEventListener(ev, (e) => {
  e.preventDefault(); dz.classList.add('over');
}));
['dragleave', 'drop'].forEach((ev) => dz.addEventListener(ev, (e) => {
  e.preventDefault(); dz.classList.remove('over');
}));
dz.addEventListener('drop', (e) => {
  const f = Array.from(e.dataTransfer.files).filter((x) => x.type.startsWith('image/'));
  if (f.length) runSearch(f);
});
window.addEventListener('paste', (e) => {
  const f = Array.from(e.clipboardData.files).filter((x) => x.type.startsWith('image/'));
  if (f.length) runSearch(f);
});

/* ─────────────────────────────────────────────────────────────── search */
// The whole reveal is held to this long so each stage is actually readable —
// the real work finishes well inside it, so this is pacing, not stalling.
// Anyone who has asked for reduced motion gets their results immediately
// instead of being made to sit through an animation they opted out of.
const MIN_SEQUENCE_MS =
  window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 300 : 5000;

async function runSearch(files) {
  state.personId = null;
  const fd = new FormData();
  Array.from(files).forEach((f) => fd.append('files', f));
  fd.append('threshold', $('#thr').value);
  fd.append('min_face_px', $('#minf').value);

  $('#emptyState').classList.add('hidden');
  $('#grid').innerHTML = '';
  $('#resultsHead').classList.add('hidden');
  $('#dropzone').classList.add('hidden');

  const t0 = performance.now();
  const heldUntil = (ms) => new Promise((r) =>
    setTimeout(r, Math.max(0, ms - (performance.now() - t0))));

  // Beat 1 starts before the request does, so the scan covers the upload
  // instead of adding time on top of it.
  scan?.begin(files[0]);

  try {
    const res = await api('/api/search', { method: 'POST', body: fd });

    if (res.error === 'no_face') {
      scan?.hide();
      $('#dropzone').classList.remove('hidden');
      showEmpty('No face detected', res.message);
      return;
    }

    // Beat 2: trace the real landmark mesh for the face we'll actually search.
    const primary = res.query_faces.find((f) => f.scan) || res.query_faces[0];
    await heldUntil(1300);
    await scan?.lock(primary && primary.scan, res.query_faces.length);
    await heldUntil(2900);
    await scan?.finish();

    // Several people in the photo? Ask who we're looking for before searching.
    if (res.query_faces.length > 1) {
      let pick;
      try {
        pick = await askWhichFace(res.query_faces);
      } catch {
        $('#dropzone').classList.remove('hidden');   // they backed out
        fileInput.value = '';
        return;
      }
      state.queryId = res.query_id;
      state.selectedFaces = pick.selected;
      state.mode = pick.mode;
      const together = pick.mode === 'all' && pick.selected.length > 1;
      startThinking(together
        ? [`Looking for all ${pick.selected.length} of them together…`,
           `Checking ${fmt(res.searched_faces)} faces…`, 'Ranking by similarity…']
        : [`Matching that face across ${fmt(res.searched_faces)} photos…`,
           'Ranking by similarity…'], 620);
      startFeed(res.searched_faces, 1600);
      const picked = await api('/api/requery', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query_id: res.query_id, selected: pick.selected,
                               mode: pick.mode,
                               threshold: parseFloat($('#thr').value),
                               min_face_px: parseFloat($('#minf').value) }),
      });
      await new Promise((r) => setTimeout(r, 1700));
      stopFeed(picked);
      await new Promise((r) => setTimeout(r, 700));
      await stopThinking();
      renderQuery(picked);
      renderResults(picked);
      return;
    }

    // Beat 3: the neural field sweeps the library, narrating real folders,
    // real filenames and a counter that lands on the true face count.
    const searchMs = Math.max(600, MIN_SEQUENCE_MS - (performance.now() - t0));
    startThinking([
      `Loading ${fmt(res.searched_faces)} face signatures…`,
      `Matching 512 dimensions across ${fmt(res.searched_faces)} faces…`,
      `${fmt(res.total_matches)} candidate${res.total_matches === 1 ? '' : 's'} above threshold…`,
      'Ranking by similarity…',
    ], 620);
    startFeed(res.searched_faces, searchMs);
    await heldUntil(MIN_SEQUENCE_MS);
    stopFeed(res);                       // settle on the real result
    await new Promise((r) => setTimeout(r, 700));
    await stopThinking();

    state.queryId = res.query_id;
    state.selectedFaces = res.selected;
    renderQuery(res);
    renderResults(res);
  } catch (e) {
    scan?.hide();
    stopThinking();
    $('#dropzone').classList.remove('hidden');
    toast('Search failed: ' + e.message, true);
  }
}

async function requery() {
  if (!state.queryId) return;
  try {
    const res = await api('/api/requery', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        query_id: state.queryId,
        selected: state.selectedFaces,
        mode: state.mode || 'any',
        threshold: parseFloat($('#thr').value),
        min_face_px: parseFloat($('#minf').value),
      }),
    });
    renderQuery(res);
    renderResults(res);
  } catch (e) {
    toast(e.message, true);
  }
}

/** Ask which face to search for, and resolve with that face's index.
 *
 * Guessing the largest face is wrong often enough to matter — in a photo of a
 * couple, or a guest standing in front of a crowd, the biggest face is not
 * necessarily the person being looked for. So when there is more than one, ask
 * rather than assume, and don't run the search until the answer comes back.
 */
function askWhichFace(faces) {
  return new Promise((resolve, reject) => {
    const panel = $('#facePick');
    const sel = new Set();

    $('#facePickTitle').textContent = 'Which face are you looking for?';
    $('#facePickHint').textContent =
      `${faces.length} faces in that photo — pick the person you want to find.`;
    $('#pickGrid').innerHTML = faces.map((f, i) => `
      <button class="pickface" data-i="${i}" type="button" aria-pressed="false">
        <span class="n">${i + 1}</span>
        <span class="tickmark">✓</span>
        <img src="${f.thumb}" alt="Face ${i + 1}">
        <span class="lbl">tap to choose</span>
      </button>`).join('');
    panel.classList.remove('hidden');

    const go = $('#pickGo'), both = $('#pickBoth'),
          either = $('#pickEither'), note = $('#pickNote');

    const refresh = () => {
      $$('#pickGrid .pickface').forEach((b) => {
        const on = sel.has(+b.dataset.i);
        b.classList.toggle('on', on);
        b.setAttribute('aria-pressed', String(on));
        b.querySelector('.lbl').textContent = on ? 'chosen' : 'tap to choose';
      });
      const n = sel.size;
      go.disabled = n !== 1;
      both.disabled = either.disabled = n < 2;
      both.textContent = n > 2 ? `Only all ${n} together` : 'Only together';
      either.textContent = n > 2 ? `All photos of the ${n}` : 'All their photos';
      note.textContent = n === 0
        ? 'Tap a face. Tap a second to search for two people.'
        : n === 1
          ? 'One person selected — or tap another face to search for two people.'
          : `${n} people selected. “Only together” shows the frames they all appear in; ` +
            `“All their photos” shows everything either of them is in, solo shots included.`;
    };

    const cleanup = () => {
      panel.classList.add('hidden');
      go.removeEventListener('click', onOne);
      both.removeEventListener('click', onAll);
      either.removeEventListener('click', onAny);
      $('#facePickCancel').removeEventListener('click', onCancel);
    };
    // "all" = every selected person must be in the photo;
    // "any" = the union, so each person's solo frames come too.
    const finish = (mode) => { const s = [...sel]; cleanup(); resolve({ selected: s, mode }); };
    const onOne = () => finish('any');
    const onAll = () => finish('all');
    const onAny = () => finish('any');
    const onCancel = () => { cleanup(); reject(new Error('cancelled')); };

    $$('#pickGrid .pickface').forEach((b) => b.addEventListener('click', () => {
      const i = +b.dataset.i;
      sel.has(i) ? sel.delete(i) : sel.add(i);
      refresh();
    }));
    go.addEventListener('click', onOne);
    both.addEventListener('click', onAll);
    either.addEventListener('click', onAny);
    $('#facePickCancel').addEventListener('click', onCancel);
    refresh();
    $$('#pickGrid .pickface')[0]?.focus();
  });
}

/* Flip between "only together" and "all their photos" on results already on
   screen — no re-upload, no second scan. */
function syncModeSwitch() {
  const multi = (state.selectedFaces || []).length > 1;
  $('#modeSwitch').classList.toggle('hidden', !multi);
  $('#modeAll').classList.toggle('on', state.mode === 'all');
  $('#modeAny').classList.toggle('on', state.mode !== 'all');
}

$$('#modeSwitch .ms-opt').forEach((b) => b.addEventListener('click', () => {
  const m = b.dataset.mode;
  if (m === state.mode) return;
  state.mode = m;
  syncModeSwitch();
  requery();
}));

function renderQuery(res) {
  $('#queryPanel').classList.remove('hidden');
  $('#dropzone').classList.add('hidden');
  $('#qfaces').innerHTML = res.query_faces.map((f, i) => `
    <div class="qface ${state.selectedFaces.includes(i) ? 'on' : ''}" data-i="${i}"
         role="button" tabindex="0" aria-pressed="${state.selectedFaces.includes(i)}">
      <img src="${f.thumb}" alt="Face ${i + 1} from your photo">
      <span>${state.selectedFaces.includes(i) ? 'searching' : 'use this'}</span>
    </div>`).join('');

  $$('#qfaces .qface').forEach((el) => {
    const pick = () => {
      const i = +el.dataset.i;
      const at = state.selectedFaces.indexOf(i);
      if (at >= 0) { if (state.selectedFaces.length > 1) state.selectedFaces.splice(at, 1); }
      else state.selectedFaces.push(i);
      if (state.selectedFaces.length < 2) state.mode = 'any';
      syncModeSwitch();
      requery();
    };
    el.addEventListener('click', pick);
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); }
    });
  });

  syncModeSwitch();
  const nSel = state.selectedFaces.length;
  $('#qhint').textContent = res.query_faces.length > 1
    ? `${res.query_faces.length} faces found — ${nSel} being searched. ` +
      'Click a face to add or remove it: pick the one person you want, or ' +
      'keep several shots of the same person selected for better results.'
    : '';
}

function showEmpty(title, msg) {
  const e = $('#emptyState');
  e.innerHTML = `<h3>${title}</h3><p class="hint">${msg}</p>`;
  e.classList.remove('hidden');
  $('#resultsHead').classList.add('hidden');
}

/** Group frames of the same moment: same folder, taken within BURST_S of
 *  each other. Returns photo_id -> burst size for the kept frame, and the set
 *  of photo ids that are the weaker frames of a burst. The kept frame is the
 *  one where the matched face is sharpest (match score breaks ties). */
const BURST_S = 2.0;
function findBursts(results) {
  const byFolder = new Map();
  for (const r of results) {
    if (!r.taken) continue;
    if (!byFolder.has(r.folder)) byFolder.set(r.folder, []);
    byFolder.get(r.folder).push(r);
  }
  const hidden = new Set(), size = new Map();
  const quality = (r) => (r.sharp ?? 0.5) * 2 + r.score;
  for (const list of byFolder.values()) {
    list.sort((a, b) => a.taken - b.taken);
    let group = [list[0]];
    const flush = () => {
      if (group.length > 1) {
        const best = group.reduce((a, b) => (quality(b) > quality(a) ? b : a));
        size.set(best.photo_id, group.length);
        for (const r of group) if (r !== best) hidden.add(r.photo_id);
      }
    };
    for (let i = 1; i < list.length; i++) {
      if (list[i].taken - list[i - 1].taken <= BURST_S) group.push(list[i]);
      else { flush(); group = [list[i]]; }
    }
    flush();
  }
  return { hidden, size };
}

/** Apply the sort and burst options to the server's results. */
function visibleResults(all) {
  let list = all.slice();
  const bursts = findBursts(list);
  if (state.hideBursts) list = list.filter((r) => !bursts.hidden.has(r.photo_id));
  if (state.sort === 'sharp') {
    list.sort((a, b) => (b.sharp ?? -1) - (a.sharp ?? -1) || b.score - a.score);
  } else if (state.sort === 'time') {
    list.sort((a, b) => (a.taken || 0) - (b.taken || 0));
  }
  return { list, bursts };
}

function syncChosen() {
  state.chosen = new Set(state.results.map((r) => r.photo_id)
    .filter((id) => !state.deselected.has(id)));
}

function renderResults(res, keepSelection = false) {
  state.lastRes = res;
  if (!keepSelection) state.deselected = new Set();
  drawResults();
}

function drawResults() {
  const res = state.lastRes;
  if (!res) return;
  const { list, bursts } = visibleResults(res.results);
  state.results = list;
  syncChosen();

  const grid = $('#grid');

  if (!res.results.length) {
    grid.innerHTML = '';
    const looser = (res.histogram || []).filter((h) => h.photos > 0)
      .sort((a, b) => b.threshold - a.threshold)[0];
    showEmpty('No photos matched',
      looser ? `Nothing at strictness ${res.threshold.toFixed(2)}. Easing it to
                ${looser.threshold.toFixed(2)} would surface ${looser.photos} photo(s).`
             : 'This person does not appear in the indexed photos.');
    return;
  }

  $('#emptyState').classList.add('hidden');
  $('#resultsHead').classList.remove('hidden');
  renderViewOpts(res.results, bursts);
  $('#resultCount').textContent = `${fmt(res.total_matches)} photo${res.total_matches === 1 ? '' : 's'}`;
  const high = res.results.filter((r) => r.confidence === 'high').length;
  const nPeople = res.people_in_query || 1;
  const together = res.mode === 'all' && nPeople > 1;
  const lead = together ? `containing all ${nPeople} people · `
             : nPeople > 1 ? `any of ${nPeople} people, together or alone · ` : '';
  $('#resultMeta').textContent = lead +
    `${high} certain · searched ${fmt(res.searched_faces)} faces in ${res.took_ms} ms` +
    (res.results.length < res.total_matches ? ` · showing first ${res.results.length}` : '');
  if (state.personId !== null) {
    $('#resultMeta').textContent = 'Wrong face in here? Press “not them” on it to take it out of this person.';
  }
  if (state.results.length < res.results.length) {
    $('#resultCount').textContent += ` · ${fmt(state.results.length)} shown`;
  }

  grid.innerHTML = state.results.map((r, i) => {
    // Keep the matched face in frame when the square cell crops the photo.
    const pos = `${((r.focus_x ?? 0.5) * 100).toFixed(1)}% ${((r.focus_y ?? 0.5) * 100).toFixed(1)}%`;
    const delay = Math.min(i * 22, 420);   // staggered reveal, capped
    const on = state.chosen.has(r.photo_id);
    const burst = bursts.size.get(r.photo_id);
    const badges = [
      r.blurry ? '<span class="badge warn" title="The face is out of focus in this frame">blurry</span>' : '',
      state.hideBursts && burst ? `<span class="badge" title="Best of ${burst} frames taken within ${BURST_S}s">best of ${burst}</span>` : '',
    ].join('');
    const notThem = state.personId !== null && r.face_id
      ? `<button class="notthem" data-face="${r.face_id}" title="This face is someone else">not them</button>` : '';
    return `
    <div class="card${on ? ' sel' : ''}" data-id="${r.photo_id}" data-i="${i}" style="animation-delay:${delay}ms">
      <div class="tick" role="checkbox" aria-checked="${on}" tabindex="0"
           aria-label="Include ${r.filename}">${ICO('check')}</div>
      ${badges ? `<div class="badges">${badges}</div>` : ''}
      ${notThem}
      <img loading="lazy" src="/api/thumb/${r.photo_id}" alt="${r.filename}"
           style="object-position:${pos}">
      <img class="facechip" loading="lazy" src="/api/face/${r.face_id}" alt=""
           onerror="this.style.display='none'">
      <div class="meta">
        <span class="name" title="${r.path}">${r.filename}</span>
        <span class="score ${r.confidence}">${r.score.toFixed(2)}</span>
      </div>
    </div>`;
  }).join('');

  $$('#grid .card').forEach((c) => {
    const tick = c.querySelector('.tick');
    c.addEventListener('click', (e) => {
      if (e.target.closest('.tick') || e.target.closest('.notthem')) return;
      openLightbox(+c.dataset.i);
    });
    c.querySelector('.notthem')?.addEventListener('click', (e) => {
      e.stopPropagation();
      removeFromPerson(+e.currentTarget.dataset.face, c);
    });
    tick.addEventListener('click', (e) => { e.stopPropagation(); toggle(c); });
    tick.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); toggle(c); }
    });
  });
  updateActions();
}

/* Sort / burst controls above the grid. */
function renderViewOpts(all, bursts) {
  const box = $('#viewOpts');
  box.classList.remove('hidden');
  $('#sortSel').value = state.sort;
  $('#burstToggle').checked = state.hideBursts;
  const nb = bursts.hidden.size;
  $('#burstNote').textContent = nb ? `${nb} near-duplicate${nb === 1 ? '' : 's'}` : 'no bursts';
  const blurry = all.filter((r) => r.blurry).length;
  const unknown = all.length && all.every((r) => r.sharp == null);
  $('#blurNote').textContent = unknown
    ? 'focus check needs a re-index (Library → Re-process)'
    : blurry ? `${blurry} blurry` : '';
}
$('#sortSel').addEventListener('change', (e) => {
  state.sort = e.target.value;
  try { localStorage.setItem('ff.sort', state.sort); } catch (err) { /* optional */ }
  drawResults();
});
$('#burstToggle').addEventListener('change', (e) => {
  state.hideBursts = e.target.checked;
  try { localStorage.setItem('ff.bursts', state.hideBursts ? '1' : '0'); } catch (err) { /* optional */ }
  drawResults();
});

function toggle(card) {
  const id = +card.dataset.id;
  const on = state.chosen.has(id);
  if (on) { state.chosen.delete(id); state.deselected.add(id); card.classList.remove('sel'); }
  else { state.chosen.add(id); state.deselected.delete(id); card.classList.add('sel'); }
  card.querySelector('.tick').setAttribute('aria-checked', String(!on));
  updateActions();
}

function updateActions() {
  const n = state.chosen.size;
  $('#zipBtn').innerHTML = ICO('download') + (n ? `Download ZIP (${n})` : 'Download ZIP');
  $('#zipBtn').disabled = !n;
  $('#copyBtn').disabled = !n;
  $('#sheetFromResults').innerHTML = ICO('grid') + (n ? `Contact sheet (${n})` : 'Contact sheet');
  $('#sheetFromResults').disabled = !n;
}

/* Build a contact sheet straight from the photos we just found. */
$('#sheetFromResults').addEventListener('click', async () => {
  const ids = state.results.map((r) => r.photo_id).filter((id) => state.chosen.has(id));
  if (!ids.length) return;

  const name = (prompt(
    'Name for the contact sheet?\n\n' +
    'Used for the filenames, e.g. "sara" gives sara-contact-page001.jpg',
    'client') || '').trim();
  if (!name) return;

  try {
    const r = await api('/api/sheet/start', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        photo_ids: ids,
        name,
        format: $('#sheetFormat').value,
        watermark: $('#wmText').value,
        title: $('#sheetTitle').value.trim() || name,
        cols: +$('#sheetCols').value,
        rows: +$('#sheetRows').value,
        page: $('#sheetPage').value,
        dpi: +$('#sheetDpi').value,
      }),
    });
    // Hand over to the Contact sheet tab so progress and pages are visible.
    $('.tab[data-view=sheets]').click();
    $('#sheetFiles').innerHTML = '';
    $('#sheetPages').innerHTML = '';
    $('#sheetDone').classList.add('hidden');
    $('#sheetGo').disabled = true;
    $('#sheetProgress').classList.remove('hidden');
    $('#sheetHint').textContent = `${fmt(r.photos)} matched photos`;
    pollSheet();
    toast(`Building a contact sheet from ${fmt(r.photos)} photos…`);
  } catch (e) { toast(e.message, true); }
});

$('#selectAll').addEventListener('click', () => {
  state.deselected.clear();
  state.chosen = new Set(state.results.map((r) => r.photo_id));
  $$('#grid .card').forEach((c) => {
    c.classList.add('sel');
    c.querySelector('.tick').setAttribute('aria-checked', 'true');
  });
  updateActions();
});
$('#selectNone').addEventListener('click', () => {
  state.results.forEach((r) => state.deselected.add(r.photo_id));
  state.chosen.clear();
  $$('#grid .card').forEach((c) => {
    c.classList.remove('sel');
    c.querySelector('.tick').setAttribute('aria-checked', 'false');
  });
  updateActions();
});

/* sliders — debounced so dragging doesn't spam the server */
let sliderTimer;
$('#thr').addEventListener('input', (e) => {
  $('#thrLabel').textContent = (+e.target.value).toFixed(2);
  clearTimeout(sliderTimer); sliderTimer = setTimeout(requery, 230);
});
$('#minf').addEventListener('input', (e) => {
  const v = +e.target.value;
  $('#minfLabel').textContent = v === 0 ? 'off' : v + 'px';
  clearTimeout(sliderTimer); sliderTimer = setTimeout(requery, 230);
});

$('#clearQuery').addEventListener('click', () => {
  state.queryId = null; state.results = []; state.chosen.clear();
  state.lastRes = null; state.personId = null;
  $('#queryPanel').classList.add('hidden');
  $('#dropzone').classList.remove('hidden');
  $('#resultsHead').classList.add('hidden');
  $('#grid').innerHTML = '';
  $('#emptyState').classList.add('hidden');
  fileInput.value = '';
});

/* ─────────────────────────────────────────────────────────────── export */
$('#zipBtn').addEventListener('click', async () => {
  const ids = Array.from(state.chosen);
  if (!ids.length) return;
  toast(`Packing ${ids.length} full-resolution originals…`, false, 9000);
  try {
    const r = await fetch('/api/export/zip', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ photo_ids: ids, name: 'whos-this-selection' }),
    });
    if (!r.ok) throw new Error('export failed');
    const blob = await r.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'whos-this-selection.zip';
    a.click();
    URL.revokeObjectURL(a.href);
    toast(`${ids.length} photos downloaded`);
  } catch (e) { toast('Export failed: ' + e.message, true); }
});

$('#copyBtn').addEventListener('click', async () => {
  const ids = Array.from(state.chosen);
  if (!ids.length) return;
  const dest = prompt('Copy the selected originals into which folder?\n\n' +
                      'Full-resolution files are copied — nothing is moved or changed.',
                      '~/Desktop/client-photos');
  if (!dest) return;
  try {
    const res = await api('/api/export/folder', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ photo_ids: ids, dest }),
    });
    toast(`Copied ${res.copied} photos to ${res.dest}`);
  } catch (e) { toast('Copy failed: ' + e.message, true); }
});

/* ───────────────────────────────────────────────────────────── lightbox */
function openLightbox(i) {
  state.lightbox = i;
  const r = state.results[i];
  if (!r) return;
  $('#lbImg').src = `/api/photo/${r.photo_id}`;
  $('#lbImg').alt = r.filename;
  $('#lbCaption').textContent = `${r.filename} — match ${r.score.toFixed(3)} (${i + 1}/${state.results.length})`;
  $('#lbDownload').href = `/api/photo/${r.photo_id}?download=true`;
  $('#lightbox').classList.remove('hidden');
  $('#lbClose').focus();
}
const closeLb = () => $('#lightbox').classList.add('hidden');
const stepLb = (d) => {
  const n = state.lightbox + d;
  if (n >= 0 && n < state.results.length) openLightbox(n);
};
$('#lbClose').addEventListener('click', closeLb);
$('#lbPrev').addEventListener('click', () => stepLb(-1));
$('#lbNext').addEventListener('click', () => stepLb(1));
$('#lightbox').addEventListener('click', (e) => { if (e.target.id === 'lightbox') closeLb(); });
window.addEventListener('keydown', (e) => {
  if ($('#lightbox').classList.contains('hidden')) return;
  if (e.key === 'Escape') closeLb();
  if (e.key === 'ArrowLeft') stepLb(-1);
  if (e.key === 'ArrowRight') stepLb(1);
});

/* ───────────────────────────────────────────────────── library indexing */
$('#indexBtn').addEventListener('click', async () => {
  const typed = $('#folderInput').value.trim();
  if (typed) { await addFolder(typed); $('#folderInput').value = ''; }
  const roots = state.queue.map((f) => f.path);
  if (!roots.length) { toast('Add a folder first', true); return; }
  try {
    await api('/api/index/start', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ roots, rescan: $('#rescan').checked }),
    });
    $('#progressBox').classList.remove('hidden');
    nets.index?.start(true);
    state.wasIndexing = true;
    pollProgress();
  } catch (e) { toast(e.message, true); }
});

$('#cancelIndex').addEventListener('click', () => fetch('/api/index/cancel', { method: 'POST' }));

// Indexing states that mean "still working" — grouping people is the last step.
const BUSY = ['running', 'scanning', 'grouping'];
const peopleNote = (p) => (p.people != null ? ` · ${fmt(p.people)} people` : '');

async function pollProgress() {
  clearInterval(state.polling);
  state.polling = setInterval(async () => {
    try {
      const p = await api('/api/index/progress');
      if (BUSY.includes(p.state)) {
        $('#progressBox').classList.remove('hidden');
        state.wasIndexing = true;
      }
      const total = Math.max(p.total, 1);
      const frac = Math.min(1, (p.done + p.skipped) / total);
      $('#progFill').style.width = (frac * 100) + '%';

      // Feed real progress into the field: it lights up as work completes,
      // and highlights the folder whose photos are being read right now.
      if (p.state === 'running') {
        nets.index?.setProgress(frac);
        if (p.roots && p.roots.length) {
          nets.index?.activate(p.roots[0], `${fmt(p.done)} of ${fmt(p.total)} read`);
        }
      } else if (p.state === 'scanning') {
        nets.index?.start(true);
      } else if (p.state === 'grouping') {
        nets.index?.setProgress(1);
      }

      const eta = p.eta
        ? ` · about ${p.eta > 90 ? Math.round(p.eta / 60) + ' min' : Math.round(p.eta) + ' s'} left`
        : '';
      $('#progText').textContent = p.state === 'grouping'
        ? 'grouping faces into people…'
        : (p.watch ? 'new photos — ' : '') +
          `${p.state} — ${fmt(p.done)} of ${fmt(total)} · ${fmt(p.faces)} faces` +
          (p.rate ? ` · ${p.rate}/s` : '') + eta;
      const t = p.timing || {};
      $('#progCurrent').textContent = (p.current || p.message || '') +
        (t.slowest && p.done >= 10 ? `   ·   slowest step: ${t.slowest} ` +
          `(read ${t.read_ms} · faces ${t.faces_ms} · save ${t.save_ms} ms/photo)` : '');

      if (['done', 'error', 'cancelled', 'idle'].includes(p.state)) {
        clearInterval(state.polling);
        state.polling = null;
        if (state.wasIndexing) {
          if (p.state === 'done') {
            nets.index?.complete();
            toast(p.watch ? `Added ${fmt(p.done)} new photo${p.done === 1 ? '' : 's'} automatically`
                          : `Indexed ${fmt(p.done)} photos · ${fmt(p.faces)} faces` + peopleNote(p));
            loadLibraryMap();          // reshape the field around the new folders
            if (p.people != null) loadPeople();   // grouped as part of the run
          }
          if (p.state === 'error') { nets.index?.stop(); toast(p.message, true); }
          if (p.state === 'cancelled') nets.index?.stop();
        }
        state.wasIndexing = false;
        refreshStats();
      }
    } catch (e) { /* keep polling */ }
  }, 700);
}
pollProgress();


/** Folder-browser markup, shared by the Library and Contact sheet pickers.
 *  The shortcut row matters on Windows, where there is nothing above C:\\ to
 *  navigate up into, and on macOS for jumping straight to an external drive. */
function browserHTML(b) {
  const roots = (b.roots || []).map((r) =>
    `<span class="b-root" data-p="${r.path}">${r.name}</span>`).join('');
  return (roots ? `<div class="b-roots">${roots}</div>` : '') +
    `<div class="b-head">${b.path}${b.images_here ? ` — ${fmt(b.images_here)} images here` : ''}</div>` +
    (b.parent ? `<div class="b-item" data-p="${b.parent}">${ICO('up')}<span>up one level</span></div>` : '') +
    b.dirs.map((d) => `<div class="b-item" data-p="${d.path}">${ICO('folder')}<span>${d.name}</span></div>`).join('');
}


/** Open the operating system's own folder chooser.
 *
 * Falls back to the built-in text browser when no native dialog exists, so the
 * picker is an upgrade rather than a dependency.
 */
async function chooseFolderNative(prompt, start) {
  const res = await api('/api/pick-folder', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ prompt, start: start || '' }),
  });
  return res.cancelled ? null : res;
}

/* folder browser */
$('#pickBtn').addEventListener('click', async () => {
  const btn = $('#pickBtn');
  btn.disabled = true;
  try {
    const picked = await chooseFolderNative('Choose a folder of photos',
                                            state.queue.at(-1)?.path || '');
    if (picked) await addFolder(picked.path);
  } catch (e) {
    browse($('#folderInput').value.trim() || '~');   // no native dialog here
  } finally { btn.disabled = false; }
});

/* Typing or pasting a path and pressing Enter queues it too. */
$('#folderInput').addEventListener('keydown', async (e) => {
  if (e.key !== 'Enter') return;
  const v = $('#folderInput').value.trim();
  if (v) { await addFolder(v); $('#folderInput').value = ''; }
});

/* ─────────────────────────────────────── drag folders onto the library */
// A browser never tells the page where a dropped folder lives — only its
// name and what is inside. So we read a few files (name + size), and the
// local server finds the folder on this computer that holds exactly those.
const folderDrop = $('#folderDrop');
const libPanel = folderDrop.closest('.panel');
const PHOTO_RE = /\.(jpe?g|png|heic|heif|webp|tiff?|bmp|dng|cr2|cr3|nef|arw|raf|orf|rw2)$/i;
let dragDepth = 0;

const hasFiles = (e) => Array.from(e.dataTransfer?.types || []).includes('Files');
const readBatch = (reader) => new Promise((ok, no) => reader.readEntries(ok, no));
const entryFile = (entry) => new Promise((ok, no) => entry.file(ok, no));

/** Up to `want` sample files from a dropped folder, spread over subfolders. */
async function folderSamples(dir, want = 12) {
  const out = [];
  const queue = [[dir, '']];
  let dirs = 0;
  while (queue.length && out.length < want && dirs < 40) {
    const [d, prefix] = queue.shift();
    dirs++;
    let entries = [];
    try { entries = await readBatch(d.createReader()); } catch { continue; }
    const files = entries.filter((x) => x.isFile && !x.name.startsWith('.'))
      .sort((a, b) => PHOTO_RE.test(b.name) - PHOTO_RE.test(a.name));
    for (const f of files.slice(0, 6)) {
      if (out.length >= want) break;
      try { out.push({ rel: prefix + f.name, size: (await entryFile(f)).size }); } catch { /* unreadable */ }
    }
    for (const x of entries) {
      if (x.isDirectory && !x.name.startsWith('.')) queue.push([x, `${prefix}${x.name}/`]);
    }
  }
  return out;
}

/** Ask which of several same-named folders was meant. Resolves to a path or null. */
function pickLocated(name, cands) {
  const box = $('#locatePick');
  return new Promise((resolve) => {
    box.innerHTML = `<p>There's more than one <b>${escapeHtml(name)}</b> on this computer — which one did you drop?</p>`
      + cands.map((c, i) => `<button class="lp-opt" data-i="${i}" title="${escapeHtml(c.path)}">${ICO('folder')}<span><bdi>${escapeHtml(c.path)}</bdi></span></button>`).join('')
      + '<div class="lp-foot"><button class="linkbtn" data-skip>skip</button></div>';
    box.classList.remove('hidden');
    const done = (v) => { box.classList.add('hidden'); box.innerHTML = ''; resolve(v); };
    box.querySelectorAll('.lp-opt').forEach((b) => b.addEventListener('click', () => done(cands[+b.dataset.i].path)));
    box.querySelector('[data-skip]').addEventListener('click', () => done(null));
    box.querySelector('.lp-opt')?.focus();
  });
}

async function locateDropped(dir) {
  const samples = await folderSamples(dir);
  const ask = () => api('/api/index/locate', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: dir.name, samples }),
  });
  let res = await ask();
  // Ran out of time without a match — usually macOS asking for permission to
  // look in Desktop/Documents the first time. Once answered, it's quick.
  if (!res.candidates?.length && res.complete === false) {
    $('#folderDropTitle').textContent = `Still looking for “${dir.name}”…`;
    res = await ask();
  }
  const c = res.candidates || [];
  if (!c.length) {
    toast(`Couldn't find “${dir.name}” on this computer — use Add folder… or paste its path`, true, 6000);
    return;
  }
  const best = c.filter((x) => x.score === c[0].score);
  const path = best.length === 1 ? best[0].path : await pickLocated(dir.name, best);
  if (path) await addFolder(path);
}

/** file:// links some file managers (mostly on Linux) put on the drag. */
function droppedFileUrls(dt) {
  return (dt.getData('text/uri-list') || '').split(/\r?\n/)
    .filter((u) => u.startsWith('file://'))
    .map((u) => {
      try {
        const p = decodeURIComponent(new URL(u).pathname);
        return /^\/[A-Za-z]:\//.test(p) ? p.slice(1) : p;   // file:///C:/x on Windows
      } catch { return null; }
    }).filter(Boolean);
}

async function onFolderDrop(dt) {
  // Everything off the DataTransfer has to be read now — it is emptied as
  // soon as this handler yields.
  const urls = droppedFileUrls(dt);
  const entries = Array.from(dt.items || [])
    .filter((i) => i.kind === 'file')
    .map((i) => (i.webkitGetAsEntry ? i.webkitGetAsEntry() : null))
    .filter(Boolean);
  const dirs = entries.filter((e) => e.isDirectory);

  if (urls.length) { for (const u of urls) await addFolder(u); return; }
  if (!dirs.length) {
    toast(entries.length
      ? 'Drop a folder here, not single files — to search with a photo, use the Search tab'
      : 'Nothing to add from that drop', true, 5000);
    return;
  }
  const title = $('#folderDropTitle');
  const was = title.textContent;
  folderDrop.classList.add('busy');
  try {
    for (const d of dirs) {
      title.textContent = `Finding “${d.name}”…`;
      try { await locateDropped(d); } catch (err) { toast(err.message, true); }
    }
  } finally {
    title.textContent = was;
    folderDrop.classList.remove('busy');
  }
}

// The whole Photo folders panel takes the drop, not just the dashed box.
libPanel.addEventListener('dragenter', (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  dragDepth++;
  folderDrop.classList.add('over');
});
libPanel.addEventListener('dragover', (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = 'copy';
});
libPanel.addEventListener('dragleave', () => {
  if (--dragDepth <= 0) { dragDepth = 0; folderDrop.classList.remove('over'); }
});
libPanel.addEventListener('drop', (e) => {
  if (!hasFiles(e) && !e.dataTransfer.getData('text/uri-list')) return;
  e.preventDefault();
  dragDepth = 0;
  folderDrop.classList.remove('over');
  onFolderDrop(e.dataTransfer);
});
// A drop that misses every target must not navigate away from the app.
window.addEventListener('dragover', (e) => { if (hasFiles(e)) e.preventDefault(); });
window.addEventListener('drop', (e) => { if (hasFiles(e)) e.preventDefault(); });

/** Queue a folder, with its real recursive photo count. */
async function addFolder(path) {
  if (state.queue.some((f) => f.path === path)) { toast('That folder is already listed'); return; }
  try {
    const info = await api('/api/index/count', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ folder: path }),
    });
    // A folder that's gone (unplugged drive, moved folder) is listed as
    // unavailable rather than announced as a failure — it may well be back
    // in a moment, and shouting about it on every page load helps nobody.
    if (!info.missing && !info.images) {
      toast(`No photos found in ${baseName(path)}`, true);
      return;
    }
    state.queue.push(info);
    renderQueue();
  } catch (e) { toast(e.message, true); }
}

function renderQueue() {
  const el = $('#folderList');
  const already = new Set(state.indexedRoots || []);
  el.innerHTML = state.queue.map((f, i) => {
    const isIndexed = already.has(f.path);
    const badge = f.missing
      ? '<span class="badge warn">not available</span>'
      : isIndexed ? '<span class="badge">indexed</span>' : '';
    const count = f.missing
      ? (f.indexed ? `${fmt(f.indexed)} photos indexed · folder not found`
                   : 'folder not found')
      : `${fmt(f.images)} photos · ${fmt(f.folders)} folder${f.folders === 1 ? '' : 's'}`;
    return `
    <div class="folder-item ${isIndexed ? 'indexed' : ''} ${f.missing ? 'missing' : ''}">
      ${ICO('folder')}
      <span class="fpath" title="${escapeHtml(f.path)}"><bdi>${escapeHtml(f.path)}</bdi></span>
      ${badge}
      <span class="fcount">${count}</span>
      <button class="fdrop" data-i="${i}" title="Remove" aria-label="Remove ${f.path}">${ICO('x')}</button>
    </div>`;
  }).join('');
  $$('#folderList .fdrop').forEach((b) => b.addEventListener('click', async () => {
    const i = +b.dataset.i;
    const f = state.queue[i];
    if (!f) return;

    // A folder that was never indexed is just a queued row — drop it.
    if (!already.has(f.path)) { state.queue.splice(i, 1); renderQueue(); return; }

    // One that is in the index has to be genuinely forgotten, or it stays
    // searchable and comes back on the next reload.
    const n = f.missing ? (f.indexed || 0) : f.images;
    if (!confirm(`Remove ${baseName(f.path)} from the index?\n\n` +
                 `${fmt(n)} photos will no longer be searchable, and the ` +
                 `people groups will be cleared so they can be rebuilt.\n\n` +
                 `Your photo files are not touched.`)) return;
    b.disabled = true;
    try {
      const res = await api('/api/index/forget', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ folder: f.path }),
      });
      state.queue.splice(i, 1);
      state.indexedRoots = res.roots_left || [];
      renderQueue();
      refreshStats();
      loadLibraryMap();
      toast(`Removed ${baseName(f.path)} — ${fmt(res.photos)} photos forgotten`);
    } catch (e) {
      b.disabled = false;
      toast(e.message, true);
    }
  }));

  const total = state.queue.reduce((a, f) => a + (f.missing ? 0 : f.images), 0);
  const btn = $('#indexBtn');
  btn.disabled = !state.queue.length;
  btn.textContent = state.queue.length
    ? `Index ${fmt(total)} photos`
    : 'Index';
}


async function browse(path) {
  try {
    const b = await api('/api/index/browse', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path }),
    });
    const el = $('#browser');
    el.classList.remove('hidden');
    el.innerHTML = browserHTML(b);
    $('#folderInput').value = b.path;
    $$('#browser .b-item, #browser .b-root').forEach((it) =>
      it.addEventListener('click', () => browse(it.dataset.p)));
  } catch (e) { toast(e.message, true); }
}

/* ───────────────────────────────────────────────────────── contact sheet */
$('#sheetPick').addEventListener('click', async () => {
  const btn = $('#sheetPick');
  btn.disabled = true;
  try {
    const picked = await chooseFolderNative('Choose the folder of photos for the contact sheet',
                                            $('#sheetFolder').value.trim());
    if (picked) {
      $('#sheetFolder').value = picked.path;
      $('#sheetBrowser').classList.add('hidden');
      $('#sheetHint').textContent = picked.images_here
        ? `${fmt(picked.images_here)} photos in ${baseName(picked.path)}` : '';
    }
  } catch (e) {
    sheetBrowse($('#sheetFolder').value.trim() || '~');
  } finally { btn.disabled = false; }
});

async function sheetBrowse(path) {
  try {
    const b = await api('/api/index/browse', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path }),
    });
    const el = $('#sheetBrowser');
    el.classList.remove('hidden');
    el.innerHTML = browserHTML(b);
    $('#sheetFolder').value = b.path;
    $$('#sheetBrowser .b-item, #sheetBrowser .b-root').forEach((it) =>
      it.addEventListener('click', () => sheetBrowse(it.dataset.p)));
  } catch (e) { toast(e.message, true); }
}

// Splitting only means something for a single PDF; JPG output is already
// one file per page.
$('#sheetFormat').addEventListener('change', (e) => {
  $('#splitWrap').classList.toggle('hidden', e.target.value !== 'pdf');
});

$('#sheetGo').addEventListener('click', async () => {
  const folder = $('#sheetFolder').value.trim();
  if (!folder) { toast('Choose a folder of photos first', true); return; }
  // Not `fmt` — that is the number formatter, and shadowing it here breaks
  // every count in this handler.
  const outFmt = $('#sheetFormat').value;
  const body = {
    folder,
    format: outFmt,
    watermark: $('#wmText').value,
    title: $('#sheetTitle').value.trim(),
    cols: +$('#sheetCols').value,
    rows: +$('#sheetRows').value,
    page: $('#sheetPage').value,
    dpi: +$('#sheetDpi').value,
    split: outFmt === 'pdf' ? +$('#sheetSplit').value : 0,
    recursive: $('#sheetRecursive').checked,
  };
  $('#sheetFiles').innerHTML = '';
  $('#sheetPages').innerHTML = '';
  $('#sheetDone').classList.add('hidden');
  $('#sheetHint').textContent = '';
  try {
    const r = await api('/api/sheet/start', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    $('#sheetGo').disabled = true;
    $('#sheetProgress').classList.remove('hidden');
    $('#sheetHint').textContent = `${fmt(r.photos)} photos found`;
    pollSheet();
  } catch (e) { toast(e.message, true); }
});

function pollSheet() {
  clearInterval(state.sheetPoll);
  state.sheetPoll = setInterval(async () => {
    try {
      const p = await api('/api/sheet/progress');
      const frac = p.total ? p.done / p.total : 0;
      $('#sheetFill').style.width = (frac * 100) + '%';
      $('#sheetText').textContent = p.state === 'running'
        ? `laying out ${fmt(p.done)} of ${fmt(p.total)} photos…`
        : (p.message || p.state);

      if (p.state === 'done' || p.state === 'error' || p.state === 'idle') {
        clearInterval(state.sheetPoll);
        $('#sheetGo').disabled = false;
        if (p.state === 'error') { toast(p.message, true); return; }
        if (p.state === 'done') {
          $('#sheetFill').style.width = '100%';
          const files = p.files || [];
          const isImg = files.length && /\.(jpe?g|png)$/i.test(files[0].name);
          const total = files.reduce((a, f) => a + (f.size_mb || 0), 0);

          $('#sheetDone').classList.remove('hidden');
          $('#sheetSummary').textContent =
            `${files.length} page${files.length === 1 ? '' : 's'} · ${total.toFixed(1)} MB total`;
          $('#sheetZip').classList.toggle('hidden', files.length < 2);

          if (isImg) {
            // Show the pages themselves — click one to open it full size.
            $('#sheetPages').innerHTML = files.map((f, i) => {
              const u = `/api/sheet/file/${encodeURIComponent(f.name)}`;
              return `<a class="sheet-page" href="${u}?download=false" target="_blank" rel="noopener">
                        <img loading="lazy" src="${u}?download=false" alt="page ${i + 1}">
                        <span class="pg"><b>Page ${i + 1}</b><span>${f.size_mb} MB</span></span>
                      </a>`;
            }).join('');
            $('#sheetFiles').innerHTML = '';
          } else {
            $('#sheetPages').innerHTML = '';
            $('#sheetFiles').innerHTML = files.map((f) => `
              <div class="sheet-file">
                ${ICO('grid')}<span class="nm">${f.name}</span>
                <span class="sz">${f.size_mb} MB</span>
                <a class="btn small" href="/api/sheet/file/${encodeURIComponent(f.name)}"
                   download>${ICO('download')}Download</a>
              </div>`).join('');
          }
          toast(`Contact sheet ready — ${files.length} page${files.length === 1 ? '' : 's'}`);
        }
      }
    } catch (e) { /* keep polling */ }
  }, 600);
}

/* ─────────────────────────────────────────────────────────────── people */
$('#clusterBtn').addEventListener('click', async () => {
  const net = $('#clusterNet');
  net.classList.remove('hidden');
  nets.cluster?.start(true);
  $('#clusterMsg').textContent = 'Regrouping faces… this can take a minute on a big library.';
  $('#clusterBtn').disabled = true;
  try {
    const r = await api('/api/people/cluster', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    });
    nets.cluster?.complete();
    $('#clusterMsg').textContent =
      `Found ${r.people} people across ${fmt(r.clustered)} faces in ${r.took_s}s.` +
      (r.names_kept ? ` Kept ${r.names_kept} name${r.names_kept === 1 ? '' : 's'}.` : '');
    setTimeout(() => { net.classList.add('hidden'); nets.cluster?.stop(); }, 900);
    loadPeople();
  } catch (e) {
    nets.cluster?.stop();
    net.classList.add('hidden');
    $('#clusterMsg').textContent = '';
    toast(e.message, true);
  } finally { $('#clusterBtn').disabled = false; }
});

/* One folder per person — the whole event delivered in a single press. */
$('#exportPeople').addEventListener('click', async () => {
  const n = $$('#peopleGrid .person').length;
  if (!n) { toast('No people yet — index a folder first', true); return; }
  if (!confirm(`Create a folder for each of the ${n} people, holding their ` +
               `full-resolution photos?\n\n` +
               `Written to the "persons" folder next to the app. The photos are ` +
               `linked, not duplicated, so this takes no extra disk space — they ` +
               `open and copy exactly like normal files.\n\n` +
               `Your originals are only ever read, never moved.`)) return;
  try {
    const r = await api('/api/people/export', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    });
    $('#exportPeople').disabled = true;
    $('#exportProgress').classList.remove('hidden');
    $('#exportDest').textContent = r.dest;
    pollExport();
  } catch (e) { toast(e.message, true); }
});

function pollExport() {
  clearInterval(state.exportPoll);
  state.exportPoll = setInterval(async () => {
    try {
      const p = await api('/api/people/export/progress');
      const frac = p.total ? p.done / p.total : 0;
      $('#exportFill').style.width = (frac * 100) + '%';
      $('#exportText').textContent = p.state === 'running'
        ? `${fmt(p.done)} of ${fmt(p.total)} people · ${p.message}`
        : (p.message || p.state);
      if (['done', 'error', 'idle'].includes(p.state)) {
        clearInterval(state.exportPoll);
        $('#exportPeople').disabled = false;
        if (p.state === 'error') toast(p.message, true);
        if (p.state === 'done') { $('#exportFill').style.width = '100%'; toast(p.message); }
      }
    } catch (e) { /* keep polling */ }
  }, 600);
}

async function loadPeople() {
  try {
    const { people } = await api('/api/people');
    state.peopleSel = new Set([...state.peopleSel].filter((id) => people.some((p) => p.id === id)));
    $('#peopleGrid').innerHTML = people.length ? people.map((p) => {
      const label = p.name || 'Person ' + (p.id + 1);
      const sel = state.peopleSel.has(p.id);
      return `
      <div class="person${sel ? ' sel' : ''}${p.name ? ' named' : ''}" data-id="${p.id}" role="button" tabindex="0">
        <span class="ptick" role="checkbox" aria-checked="${sel}" tabindex="0"
              aria-label="Select ${escapeHtml(label)} to merge">${ICO('check')}</span>
        <img loading="lazy" src="/api/face/${p.cover}" alt="${escapeHtml(label)}"
             onerror="this.style.visibility='hidden'">
        <button class="nm" title="Rename">${escapeHtml(label)}</button>
        <div class="n">${p.n_photos} photo${p.n_photos === 1 ? '' : 's'}</div>
      </div>`;
    }).join('')
      : '<p class="hint">No people yet — index a folder and everyone in it shows up here.</p>';

    $$('#peopleGrid .person').forEach((el) => {
      const id = +el.dataset.id;
      const go = () => showPerson(id);
      el.addEventListener('click', (e) => {
        if (e.target.closest('.ptick') || e.target.closest('.nm') || e.target.closest('.nm-edit')) return;
        go();
      });
      el.addEventListener('keydown', (e) => {
        if (e.target !== el) return;
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); }
      });
      const tick = el.querySelector('.ptick');
      const flip = (e) => {
        e.stopPropagation();
        if (state.peopleSel.has(id)) state.peopleSel.delete(id); else state.peopleSel.add(id);
        const on = state.peopleSel.has(id);
        el.classList.toggle('sel', on);
        tick.setAttribute('aria-checked', String(on));
        updateMerge();
      };
      tick.addEventListener('click', flip);
      tick.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); flip(e); }
      });
      el.querySelector('.nm').addEventListener('click', (e) => { e.stopPropagation(); renamePerson(id, el); });
    });
    updateMerge();
  } catch (e) { /* ignore */ }
}

const HTML_ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
function escapeHtml(t) {
  return String(t ?? '').replace(/[&<>"']/g, (c) => HTML_ESC[c]);
}

/* Rename in place: the name becomes an input; Enter saves, Escape cancels. */
function renamePerson(id, card) {
  const btn = card.querySelector('.nm');
  const current = card.classList.contains('named') ? btn.textContent : '';
  const input = document.createElement('input');
  input.className = 'nm-edit';
  input.value = current;
  input.placeholder = 'Name';
  input.maxLength = 60;
  input.setAttribute('aria-label', 'Person name');
  btn.replaceWith(input);
  input.focus();
  input.select();
  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    if (save && input.value.trim() !== current) {
      try {
        await api(`/api/people/${id}/name`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: input.value.trim() }),
        });
      } catch (e) { toast(e.message, true); }
    }
    loadPeople();
  };
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') finish(true);
    if (e.key === 'Escape') finish(false);
  });
  input.addEventListener('blur', () => finish(true));
  input.addEventListener('click', (e) => e.stopPropagation());
}

function updateMerge() {
  const n = state.peopleSel.size;
  const b = $('#mergeBtn');
  b.classList.toggle('hidden', n < 2);
  b.innerHTML = ICO('layers') + `Merge ${n} into one person`;
}

$('#mergeBtn').addEventListener('click', async () => {
  const ids = [...state.peopleSel];
  if (ids.length < 2) return;
  try {
    await api('/api/people/merge', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids }),
    });
    state.peopleSel.clear();
    toast(`Merged ${ids.length} groups`);
    loadPeople();
  } catch (e) { toast(e.message, true); }
});

async function removeFromPerson(faceId, card) {
  try {
    await api('/api/people/remove-face', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ face_id: faceId }),
    });
    const id = +card.dataset.id;
    state.lastRes.results = state.lastRes.results.filter((r) => r.photo_id !== id);
    state.lastRes.total_matches = state.lastRes.results.length;
    drawResults();
    toast('Removed from this person');
  } catch (e) { toast(e.message, true); }
}

/* Names out to other tools. */
$('#xmpBtn').addEventListener('click', async () => {
  if (!confirm('Write the people you have named as keywords into XMP sidecar files ' +
               'next to your photos (IMG_0001.xmp beside IMG_0001.CR3)?\n\n' +
               'Lightroom, Bridge, Capture One, darktable and digiKam read them. ' +
               'Your photos are not changed, and sidecars made by other apps are ' +
               'left alone.')) return;
  try {
    const r = await api('/api/people/xmp', { method: 'POST' });
    toast(`Wrote ${r.written} sidecar${r.written === 1 ? '' : 's'}` +
          (r.skipped_existing ? ` · skipped ${r.skipped_existing} made by other apps` : '') +
          (r.failed ? ` · ${r.failed} failed` : ''), !!r.failed, 6000);
  } catch (e) { toast(e.message, true); }
});
$('#csvBtn').addEventListener('click', async () => {
  try {
    const r = await fetch('/api/people/keywords.csv');
    if (!r.ok) throw new Error((await r.json()).detail || 'export failed');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(await r.blob());
    a.download = 'people.csv';
    a.click();
    URL.revokeObjectURL(a.href);
  } catch (e) { toast(e.message, true); }
});

async function showPerson(id) {
  const res = await api(`/api/people/${id}/photos`);
  state.personId = id;
  $$('.tab').forEach((x) => { x.classList.remove('active'); x.setAttribute('aria-selected', 'false'); });
  const t = $('.tab[data-view=search]');
  t.classList.add('active'); t.setAttribute('aria-selected', 'true');
  $$('.view').forEach((v) => v.classList.remove('active'));
  $('#view-search').classList.add('active');
  $('#queryPanel').classList.add('hidden');
  $('#dropzone').classList.remove('hidden');
  state.queryId = null;
  renderResults({
    results: res.results.map((r) => ({ ...r, score: 1, confidence: 'high' })),
    total_matches: res.results.length, searched_faces: 0, took_ms: 0, threshold: 0, histogram: [],
  });
  window.scrollTo({ top: 0, behavior: 'smooth' });
}


/* ─────────────────────────────────────────────── watch folders + doctor */
$('#watchToggle').addEventListener('change', async (e) => {
  try {
    await api('/api/watch', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: e.target.checked }),
    });
    toast(e.target.checked
      ? 'Watching your folders — new photos are indexed automatically'
      : 'Stopped watching folders');
    refreshStats();
  } catch (err) { e.target.checked = !e.target.checked; toast(err.message, true); }
});

/* A watcher run starts without anyone pressing Index: notice it and show it.
   Small batches finish between two checks, so finished runs are announced
   too, once each (keyed by their finish time). */
setInterval(async () => {
  if (state.polling) return;
  try {
    const p = await api('/api/index/progress');
    if (BUSY.includes(p.state)) {
      state.wasIndexing = true;
      pollProgress();
      return;
    }
    if (p.watch && p.state === 'done' && p.finished) {
      if (state.lastWatchDone !== undefined && p.finished !== state.lastWatchDone && p.done) {
        toast(`Added ${fmt(p.done)} new photo${p.done === 1 ? '' : 's'} automatically` + peopleNote(p));
        refreshStats();
        loadLibraryMap();
        if (p.people != null) loadPeople();
      }
      state.lastWatchDone = p.finished;
    } else if (state.lastWatchDone === undefined) {
      state.lastWatchDone = null;
    }
  } catch (e) { /* server busy */ }
}, 4000);

async function runDoctor() {
  const box = $('#doctorOut');
  box.classList.remove('hidden');
  box.innerHTML = '<p class="hint">Checking…</p>';
  try {
    const d = await api('/api/doctor');
    const icon = { ok: '✓', warn: '!', fail: '✗' };
    box.innerHTML = d.checks.map((c) => `
      <div class="chk ${c.status}">
        <span class="chk-i" aria-label="${c.status}">${icon[c.status]}</span>
        <div><b>${escapeHtml(c.name)}</b> <span>${escapeHtml(c.detail)}</span>
          ${c.fix && c.status !== 'ok' ? `<div class="hint">${escapeHtml(c.fix)}</div>` : ''}
        </div>
      </div>`).join('') +
      `<button class="btn ghost small" id="doctorCopy">${ICO('copy')}Copy report for a bug report</button>`;
    $('#doctorCopy').addEventListener('click', async () => {
      try { await navigator.clipboard.writeText(d.report); toast('Report copied'); }
      catch (e) { toast('Could not copy — select the text instead', true); }
    });
  } catch (e) { box.innerHTML = `<p class="hint">${escapeHtml(e.message)}</p>`; }
}
$('#doctorBtn').addEventListener('click', runDoctor);

/* The status bar doubles as the way in when something is wrong. */
$('#status').addEventListener('click', () => {
  if (!$('#status').classList.contains('clickable')) return;
  $('.tab[data-view=library]').click();
  runDoctor();
  $('#doctorOut').scrollIntoView({ behavior: 'smooth', block: 'center' });
});
