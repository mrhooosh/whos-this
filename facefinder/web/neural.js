/* NeuralNet — the neural field for Who's this?  (by MR_hooosh)
 *
 * A constellation of hub clusters: bright cores ringed by haloes, each feeding
 * a spray of satellites, with long links stitching the clusters together —
 * the shape of an associative memory rather than a textbook layer diagram.
 *
 *   • indeterminate → a soft-edged band sweeps through: the app is thinking
 *   • determinate   → the lit region tracks real progress, so indexing 10,000
 *                     photos literally energises the field as it goes
 *
 * The host keeps a fixed aspect-ratio and the SVG scales uniformly inside it,
 * so the radial geometry stays truly radial at any width — no measuring, no
 * rebuilding on resize, and hubs never smear into ellipses.
 *
 * Signals travel as normalised dashes (pathLength=100), so one crosses a short
 * spoke and a long inter-hub link in the same time. Only mask-position and
 * stroke-dashoffset animate, keeping this cheap while the indexer hammers the
 * CPU underneath.
 */
'use strict';

(function (global) {
  let uid = 0;
  const NS = 'http://www.w3.org/2000/svg';
  const VW = 1200, VH = 340;                       // view space
  const el = (n, a) => {
    const e = document.createElementNS(NS, n);
    for (const k in a) e.setAttribute(k, a[k]);
    return e;
  };
  const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const rnd = (a, b) => a + Math.random() * (b - a);

  // Cluster tints, cycled hub by hub.
  // Apple system colours: cyan, blue, indigo, purple, teal.
  const TINTS = ['#64D2FF', '#0A84FF', '#5E5CE6', '#BF5AF2', '#40C8E0'];

  class NeuralNet {
    constructor(host, opts = {}) {
      this.host = typeof host === 'string' ? document.querySelector(host) : host;
      if (!this.host) return;
      this.hubCount = opts.hubs || 5;
      this.signals = opts.signals ?? 18;
      this.density = opts.density ?? 1;             // scales satellites per hub
      this.showLabels = opts.labels !== false;
      this.clusters = null;                          // real folders, once known
      this.id = 'nn' + (++uid);
      this._p = 0;

      this.host.classList.add('nn-host');
      this._build();
    }

    /** Rebuild the field from the real library: one hub per folder, satellites
     *  in proportion to how many photos that folder actually holds.
     *
     *  Someone indexing a single event has one folder, which would draw one
     *  lonely hub. Rather than pad with invented clusters, big folders are
     *  split into equal parts — each hub is still a real slice of real photos,
     *  and says so on its label. */
    setLibrary(folders, target = 5) {
      if (!folders || !folders.length) return;

      let parts = folders.slice(0, 6).map((f) => ({
        label: f.name || f.path, path: f.path,
        photos: f.photos || 0, faces: f.faces || 0, part: 0, of: 1,
      }));

      while (parts.length < target) {
        parts.sort((a, b) => b.photos - a.photos);
        const big = parts[0];
        if (!big || big.photos < 8) break;          // too small to divide sensibly
        parts.shift();
        const of = big.of + 1;
        const per = Math.floor(big.photos / 2);
        const fper = Math.round(big.faces / 2);
        parts.push(
          { ...big, photos: per, faces: fper, of },
          { ...big, photos: big.photos - per, faces: big.faces - fper, of },
        );
      }

      // Number the shards of each folder so two hubs never read identically.
      const seen = {};
      parts.forEach((p) => { seen[p.path] = (seen[p.path] || 0) + 1; p.part = seen[p.path]; });
      const totals = { ...seen };

      const max = Math.max(...parts.map((p) => p.photos || 1), 1);
      this.clusters = parts.map((p) => ({
        label: totals[p.path] > 1 ? `${p.label} ${p.part}/${totals[p.path]}` : p.label,
        path: p.path,
        photos: p.photos, faces: p.faces,
        weight: Math.max(0.25, (p.photos || 1) / max),
      }));
      this.hubCount = this.clusters.length;
      this._build();
    }

    /* ---------------------------------------------------------- geometry */
    _layout() {
      const hubs = [];
      const nodes = [];
      const edges = [];      // [x1,y1,x2,y2, kind]

      // Spread hubs on a jittered grid so they never clump or line up.
      const cols = Math.ceil(this.hubCount / 2);
      let i = 0;
      for (let c = 0; c < cols && i < this.hubCount; c++) {
        for (let r = 0; r < 2 && i < this.hubCount; r++, i++) {
          const cellW = VW / cols;
          const cl = this.clusters ? this.clusters[i] : null;
          hubs.push({
            x: cellW * c + cellW / 2 + rnd(-cellW * 0.12, cellW * 0.12),
            y: VH * (r === 0 ? 0.32 : 0.7) + rnd(-28, 28),
            tint: TINTS[i % TINTS.length],
            // Bigger folders get bigger, busier hubs.
            r: cl ? 6 + cl.weight * 4.5 : rnd(7, 9.5),
            weight: cl ? cl.weight : 1,
            label: cl ? cl.label : null,
            photos: cl ? cl.photos : 0,
            faces: cl ? cl.faces : 0,
            path: cl ? cl.path : null,
          });
        }
      }

      hubs.forEach((h) => {
        const n = Math.round(rnd(16, 26) * this.density * (this.clusters ? 0.45 + h.weight * 0.75 : 1));
        const a0 = rnd(0, Math.PI * 2);
        for (let s = 0; s < n; s++) {
          // Uneven angular spacing reads as organic; perfect spokes read as a gear.
          const ang = a0 + (s / n) * Math.PI * 2 + rnd(-0.16, 0.16);
          const rad = rnd(46, 132);
          const p = {
            x: h.x + Math.cos(ang) * rad,
            y: h.y + Math.sin(ang) * rad * 0.86,   // slight squash: fills the band
            r: rnd(2.2, 4.6), tint: h.tint,
          };
          if (p.x < -40 || p.x > VW + 40 || p.y < -30 || p.y > VH + 30) continue;
          nodes.push(p);
          edges.push([h.x, h.y, p.x, p.y, 'spoke']);

          // A few satellites branch again — the fractal look in the reference.
          if (Math.random() < 0.28) {
            const sub = Math.round(rnd(2, 4));
            for (let k = 0; k < sub; k++) {
              const a2 = ang + rnd(-0.55, 0.55);
              const r2 = rnd(16, 40);
              const q = {
                x: p.x + Math.cos(a2) * r2,
                y: p.y + Math.sin(a2) * r2 * 0.86,
                r: rnd(1.6, 2.8), tint: h.tint,
              };
              if (q.x < -40 || q.x > VW + 40 || q.y < -30 || q.y > VH + 30) continue;
              nodes.push(q);
              edges.push([p.x, p.y, q.x, q.y, 'twig']);
            }
          }
        }
      });

      // Long links between hubs, plus a few cross-cluster strands.
      for (let a = 0; a < hubs.length; a++) {
        for (let b = a + 1; b < hubs.length; b++) {
          const d = Math.hypot(hubs[a].x - hubs[b].x, hubs[a].y - hubs[b].y);
          if (d < VW * 0.46) edges.push([hubs[a].x, hubs[a].y, hubs[b].x, hubs[b].y, 'trunk']);
        }
      }
      for (let k = 0; k < 14 && nodes.length > 2; k++) {
        const p = nodes[Math.floor(Math.random() * nodes.length)];
        const q = nodes[Math.floor(Math.random() * nodes.length)];
        const d = Math.hypot(p.x - q.x, p.y - q.y);
        if (d > 90 && d < VW * 0.4) edges.push([p.x, p.y, q.x, q.y, 'cross']);
      }

      return { hubs, nodes, edges };
    }

    _build() {
      const { hubs, nodes, edges } = this._layout();

      // Uniform scaling: the host owns the aspect ratio, so nothing stretches.
      const svg = el('svg', {
        viewBox: `0 0 ${VW} ${VH}`, preserveAspectRatio: 'xMidYMid meet',
        class: 'nn-svg', 'aria-hidden': 'true', focusable: 'false',
      });

      const defs = el('defs');
      const dot = el('pattern', {
        id: `${this.id}-dots`, width: 26, height: 26, patternUnits: 'userSpaceOnUse',
      });
      dot.appendChild(el('circle', { cx: 1.2, cy: 1.2, r: 1.2, class: 'nn-grid-dot' }));
      defs.appendChild(dot);
      svg.appendChild(defs);
      svg.appendChild(el('rect', {
        x: 0, y: 0, width: VW, height: VH, fill: `url(#${this.id}-dots)`, class: 'nn-grid',
      }));

      const drawField = (cls) => {
        const g = el('g', { class: cls });
        edges.forEach(([x1, y1, x2, y2, kind]) =>
          g.appendChild(el('line', { x1, y1, x2, y2, class: 'e-' + kind })));
        nodes.forEach((n) =>
          g.appendChild(el('circle', { cx: n.x, cy: n.y, r: n.r, style: `--tint:${n.tint}` })));
        hubs.forEach((h) => {
          // Concentric haloes give the cores their glow.
          [3.1, 2.2, 1.5].forEach((m, i) => g.appendChild(el('circle', {
            cx: h.x, cy: h.y, r: h.r * m, class: 'nn-halo h' + i, style: `--tint:${h.tint}`,
          })));
          g.appendChild(el('circle', { cx: h.x, cy: h.y, r: h.r, class: 'nn-hub', style: `--tint:${h.tint}` }));
        });
        return g;
      };

      svg.appendChild(drawField('nn-base'));
      this.live = drawField('nn-live');
      svg.appendChild(this.live);

      // Folder captions: the field is labelled with the real library.
      this.hubEls = [];
      if (this.showLabels && this.clusters) {
        const lg = el('g', { class: 'nn-labels' });
        hubs.forEach((h, i) => {
          const gg = el('g', { class: 'nn-label', style: `--tint:${h.tint}` });
          const name = el('text', { x: h.x, y: h.y - h.r - 16, class: 'nn-label-name' });
          name.textContent = h.label || '';
          const cnt = el('text', { x: h.x, y: h.y - h.r - 4, class: 'nn-label-count' });
          cnt.textContent = `${h.photos.toLocaleString()} photos · ${h.faces.toLocaleString()} faces`;
          gg.append(name, cnt);
          lg.appendChild(gg);
          this.hubEls.push({ hub: h, label: gg, count: cnt });
        });
        svg.appendChild(lg);
      }

      // Signals: a short dash running along a connection.
      if (!reduced() && this.signals > 0 && edges.length) {
        const style = document.createElement('style');
        let css = '';
        const sg = el('g', { class: 'nn-signals' });
        const pool = [...edges].filter((e) => e[4] !== 'twig')
          .sort(() => Math.random() - 0.5)
          .slice(0, Math.min(this.signals, edges.length));
        pool.forEach(([x1, y1, x2, y2], i) => {
          const name = `${this.id}-s${i}`;
          const dur = (1.5 + Math.random() * 1.8).toFixed(2);
          const delay = (Math.random() * 2.6).toFixed(2);
          css += `@keyframes ${name}{`
               + `0%{stroke-dashoffset:100;opacity:0}`
               + `14%{opacity:1}78%{opacity:1}`
               + `100%{stroke-dashoffset:0;opacity:0}}`
               + `.${name}{animation:${name} ${dur}s ${delay}s infinite linear}`;
          sg.appendChild(el('line', {
            x1, y1, x2, y2, pathLength: 100, 'stroke-dasharray': '6 94',
            class: `nn-signal ${name}`,
          }));
        });
        style.textContent = css;
        this._style?.remove();
        this._style = style;
        document.head.appendChild(style);
        svg.appendChild(sg);
      }

      this.svg = svg;
      this.host.replaceChildren(svg);
      this._apply();
    }

    /* ------------------------------------------------------------ control */
    _apply() {
      // Percentage clip — no pixel maths, so it survives any resize.
      this.live.style.clipPath = `inset(0 ${(100 - this._p * 100).toFixed(2)}% 0 0)`;
    }

    start(indeterminate = true) {
      this.host.classList.add('nn-on');
      if (indeterminate) {
        this.live.style.clipPath = 'inset(0 0 0 0)';   // mask does the sweeping
        this.host.classList.add('nn-sweep');
      }
    }

    stop() {
      this._p = 0;
      this.host.classList.remove('nn-on', 'nn-sweep', 'nn-done');
      this._apply();
    }

    /** p in 0..1 — switches the field to determinate mode. */
    setProgress(p) {
      this._p = Math.max(0, Math.min(1, p || 0));
      this.host.classList.add('nn-on');
      this.host.classList.remove('nn-sweep');
      this._apply();
    }

    /** Highlight the hub for one folder — used while a real folder is being
     *  traversed, or when it turns out to hold matches. */
    activate(pathOrIndex, note) {
      if (!this.hubEls || !this.hubEls.length) return;
      const i = typeof pathOrIndex === 'number'
        ? pathOrIndex
        : this.hubEls.findIndex((h) => h.hub.path === pathOrIndex);
      this.hubEls.forEach((h, k) => h.label.classList.toggle('on', k === i));
      if (i >= 0 && note) this.hubEls[i].count.textContent = note;
    }

    /** Permanently flare the folders that actually contained matches.
     *
     *  A folder drawn as several shards flares all of them, but the count is
     *  written once: the shards are arbitrary slices, so claiming "11 matches"
     *  on each of five would read as 55. The rest keep their own real counts. */
    markMatches(byFolder) {
      if (!this.hubEls || !byFolder) return;
      this.resetLabels();
      byFolder.forEach(({ folder, matches }) => {
        const hits = this.hubEls.filter((x) => x.hub.path === folder);
        hits.forEach((h, i) => {
          h.label.classList.add('hit');
          if (i === 0) {
            const name = h.hub.label ? h.hub.label.split(' ')[0] : 'this folder';
            h.count.textContent = `${matches} match${matches === 1 ? '' : 'es'} in ${name}`;
          }
        });
      });
    }

    /** How many hubs are drawn — lets callers step through them. */
    get hubCountDrawn() { return (this.hubEls || []).length; }

    /** Restore the resting captions. */
    resetLabels() {
      (this.hubEls || []).forEach(({ hub, label, count }) => {
        label.classList.remove('on', 'hit');
        count.textContent = `${hub.photos.toLocaleString()} photos · ${hub.faces.toLocaleString()} faces`;
      });
    }

    /** Finish: flood the whole field, then settle. */
    complete() {
      this._p = 1;
      this.host.classList.add('nn-on');
      this.host.classList.remove('nn-sweep');
      this._apply();
      this.host.classList.add('nn-done');
      setTimeout(() => this.host.classList.remove('nn-done'), 1400);
    }

    destroy() {
      this._style?.remove();
      this.host.replaceChildren();
    }
  }

  global.NeuralNet = NeuralNet;
})(window);
