/* FaceScan — the face-scanning sequence for Who's this?  (by MR_hooosh)
 *
 * Runs while the real work happens, in three beats:
 *
 *   1. DETECTING — the photo the user just picked, shown instantly from a local
 *      object URL with a scan line sweeping it. This covers the upload, so the
 *      animation is filling real waiting time rather than inventing delay.
 *   2. LOCKED    — cross-fades to the detected face and traces the model's
 *      actual 106-point landmark mesh: points light up as the scan line reaches
 *      them, then the wireframe draws itself in. Nothing here is decorative —
 *      it is the same geometry the recogniser aligned the face with.
 *   3. hand off  — the neural net takes over for the library search.
 *
 * Every stage resolves a promise, so the caller can await the sequence while
 * the network request runs in parallel and simply join the two.
 */
'use strict';

(function (global) {
  const NS = 'http://www.w3.org/2000/svg';
  const S = 320;                                   // mesh coordinate space
  const el = (n, a) => {
    const e = document.createElementNS(NS, n);
    for (const k in a) e.setAttribute(k, a[k]);
    return e;
  };
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  class FaceScan {
    constructor(root) {
      this.root = typeof root === 'string' ? document.querySelector(root) : root;
      this.img = this.root.querySelector('.scan-img');
      this.face = this.root.querySelector('.scan-face');
      this.mesh = this.root.querySelector('.scan-mesh');
      this.status = this.root.querySelector('.scan-status');
      this.readout = this.root.querySelector('.scan-readout');
      this._url = null;
    }

    /* Beat 1 — show the user's own photo immediately. */
    begin(file) {
      this.root.classList.remove('hidden', 'locked', 'done');
      this.root.classList.add('scanning');
      this.mesh.replaceChildren();
      this.face.classList.remove('show');
      this._revoke();
      if (file) {
        this._url = URL.createObjectURL(file);
        this.img.src = this._url;
      }
      this.img.classList.add('show');
      this._say('DETECTING FACE', '');
      this._t0 = performance.now();
    }

    /* Beat 2 — swap to the detected face and trace the real mesh. */
    async lock(scan, faceCount) {
      // Let the "detecting" beat breathe a little even on a fast machine.
      const elapsed = performance.now() - (this._t0 || 0);
      if (elapsed < 700) await wait(700 - elapsed);

      if (!scan || !scan.points || !scan.points.length) {
        this._say('FACE FOUND', faceCount ? `${faceCount} face(s)` : '');
        await wait(reduced() ? 0 : 260);
        return;
      }

      this.face.src = scan.image;
      this.face.classList.add('show');
      this.img.classList.remove('show');
      this.root.classList.add('locked');
      this._say('MAPPING GEOMETRY', `${scan.points.length} points`);

      this._draw(scan);
      if (reduced()) { this.root.classList.add('done'); return; }

      await wait(900);
      this._say('FACE LOCKED', `${scan.points.length} points · ${scan.edges.length} links`);
      this.root.classList.add('done');
      await wait(420);
    }

    /* Beat 3 — hand the stage over to the neural search. */
    async finish() {
      this.root.classList.add('fading');
      await wait(reduced() ? 0 : 300);
      this.root.classList.add('hidden');
      this.root.classList.remove('scanning', 'locked', 'done', 'fading');
      this._revoke();
    }

    hide() {
      this.root.classList.add('hidden');
      this.root.classList.remove('scanning', 'locked', 'done', 'fading');
      this._revoke();
    }

    /* ------------------------------------------------------------ drawing */
    _draw({ points, edges }) {
      const svg = this.mesh;
      svg.setAttribute('viewBox', `0 0 ${S} ${S}`);
      svg.replaceChildren();

      const pts = points.map(([x, y]) => [x * S, y * S]);
      const gE = el('g', { class: 'scan-edges' });
      const gP = el('g', { class: 'scan-pts' });

      // Delay each element by how far down the face it sits, so the wireframe
      // materialises in the wake of the scan line instead of all at once.
      const SWEEP = 800;
      (edges || []).forEach(([a, b]) => {
        const [x1, y1] = pts[a], [x2, y2] = pts[b];
        const line = el('line', {
          x1, y1, x2, y2, pathLength: 1, class: 'scan-edge',
          'vector-effect': 'non-scaling-stroke',
        });
        line.style.animationDelay = ((y1 + y2) / 2 / S) * SWEEP + 120 + 'ms';
        gE.appendChild(line);
      });

      pts.forEach(([x, y]) => {
        const r = el('rect', { x: x - 2.6, y: y - 2.6, width: 5.2, height: 5.2, class: 'scan-pt' });
        r.style.animationDelay = (y / S) * SWEEP + 'ms';
        gP.appendChild(r);
      });

      svg.append(gE, gP);
    }

    _say(main, sub) {
      this.status.textContent = main;
      this.readout.textContent = sub || '';
    }

    _revoke() {
      if (this._url) { URL.revokeObjectURL(this._url); this._url = null; }
    }
  }

  global.FaceScan = FaceScan;
})(window);
