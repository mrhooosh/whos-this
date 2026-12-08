/*
 * Liquid Glass for Who's this? — built with Glisse.
 *
 * The app itself is plain JavaScript that builds its DOM directly, so instead
 * of rewriting it in React this bridge brings Glisse to the elements it
 * already has, without replacing them (every id and event listener the app
 * set up keeps working):
 *
 *   - surfaces (top bar, panels, drop areas, toasts, lightbox controls) and
 *     every .btn get Glisse's material: its refraction and its press,
 *   - text fields and dropdowns are wrapped the way Glisse's Input and Select
 *     wrap theirs,
 *   - checkboxes become Glisse Switches, range inputs Glisse Sliders, and the
 *     section tabs a Glisse SegmentedControl. The original inputs stay in the
 *     page, hidden, and both sides are kept in sync, so the app reads and
 *     writes them exactly as before.
 */
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { createRoot } from "react-dom/client";
import {
  SegmentedControl, Slider, Switch,
  __usePress as usePress, __useRefraction as useRefraction,
} from "glisse";

const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

/* ───────────────────────────── 1. the material on the app's own elements */

const SURFACES = [
  ".topbar", ".panel", ".dropzone", ".folder-drop", ".scanstage", ".thinking",
  ".toast", ".lb-bar", ".lb-close", ".lb-nav", ".locate-pick", ".modeswitch",
].join(",");
const PRESSABLE = "button.btn, a.btn, .lb-close, .lb-nav";

const glassed = new Map();          // element → { key, press }
let seq = 0;
let rerender = () => {};
let queued = false;
const refresh = () => {
  if (queued) return;
  queued = true;
  queueMicrotask(() => { queued = false; rerender(); });
};

function Attach({ el, press }) {
  const ref = useRef(el);
  useRefraction(ref);
  usePress(ref, press);
  return null;
}

function Layer() {
  const [, bump] = useState(0);
  useEffect(() => {
    rerender = () => bump((n) => n + 1);
    return () => { rerender = () => {}; };
  }, []);
  return [...glassed].map(([el, o]) => <Attach key={o.key} el={el} press={o.press} />);
}

function glass(el, press = false) {
  if (glassed.has(el)) return;
  el.classList.add("lg-glass");
  glassed.set(el, { key: ++seq, press });
  refresh();
}

function upgradeButton(b) {
  if (b.dataset.lg) return;
  b.dataset.lg = "";
  b.classList.add("lg-button");
  if (b.classList.contains("primary")) b.dataset.variant = "filled";
  if (b.classList.contains("small")) b.dataset.size = "sm";
  if (b.classList.contains("danger")) b.dataset.destructive = "";
  glass(b, true);
}

function upgrade(root) {
  if (!(root instanceof Element)) return;
  const all = (sel) => (root.matches(sel) ? [root] : []).concat($$(sel, root));
  all(SURFACES).forEach((el) => glass(el, el.matches(PRESSABLE)));
  all("button.btn, a.btn").forEach(upgradeButton);
}

function prune() {
  let gone = false;
  for (const el of glassed.keys()) {
    if (!el.isConnected) { glassed.delete(el); gone = true; }
  }
  if (gone) refresh();
}

/* ──────────────────────────────── 2. fields wrapped like Glisse's own */

function wrap(el, tag, className) {
  const w = document.createElement(tag);
  w.className = className;
  el.parentNode.insertBefore(w, el);
  w.appendChild(el);
  return w;
}

const CHEVRON = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="m5 6.5 3-3 3 3M5 9.5l3 3 3-3"></path></svg>';

function wrapFields() {
  $$('input[type=text], input[type=search], input:not([type])').forEach((inp) => {
    if (inp.closest(".lg-input") || inp.hidden) return;
    glass(wrap(inp, "div", "lg-input ff-field"));
  });
  $$("select").forEach((sel) => {
    if (sel.closest(".lg-select")) return;
    const w = wrap(sel, "span", "lg-select ff-field");
    w.insertAdjacentHTML("beforeend", CHEVRON);
    glass(w);
  });
}

/* ───────────────────── 3. Switch / Slider / SegmentedControl, kept in sync */

// The app sets input.checked / input.value / input.disabled directly, which
// fires no event. Shadow those properties on each mirrored input so every
// write announces itself and the glass control can follow.
function announceWrites(input, props) {
  for (const prop of props) {
    const d = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, prop);
    Object.defineProperty(input, prop, {
      configurable: true,
      get() { return d.get.call(this); },
      set(v) { d.set.call(this, v); this.dispatchEvent(new Event("lg-sync")); },
    });
  }
}

function useInput(input, read) {
  return useSyncExternalStore((onChange) => {
    const evs = ["lg-sync", "change", "input"];
    evs.forEach((e) => input.addEventListener(e, onChange));
    return () => evs.forEach((e) => input.removeEventListener(e, onChange));
  }, () => read(input));
}

const fire = (el, ...types) => types.forEach((t) => el.dispatchEvent(new Event(t, { bubbles: true })));

function SwitchFor({ input, label }) {
  const checked = useInput(input, (i) => i.checked);
  const disabled = useInput(input, (i) => i.disabled);
  return (
    <Switch
      aria-label={label}
      checked={checked}
      disabled={disabled}
      onCheckedChange={(v) => { input.checked = v; fire(input, "input", "change"); }}
    />
  );
}

function SliderFor({ input, label }) {
  const value = useInput(input, (i) => +i.value);
  return (
    <Slider
      aria-label={label}
      min={+input.min || 0}
      max={+input.max || 100}
      step={+input.step || 1}
      value={value}
      onValueChange={(v) => { input.value = String(v); fire(input, "input"); }}
    />
  );
}

function Sections({ tabs }) {
  const items = useMemo(() => tabs.map((t) => ({
    value: t.dataset.view,
    label: (
      <span className="seg-label">
        <svg className="ico" aria-hidden="true"><use href={t.querySelector("use")?.getAttribute("href")} /></svg>
        <span className="seg-text">{t.textContent.trim()}</span>
      </span>
    ),
  })), [tabs]);
  const active = useSyncExternalStore((onChange) => {
    const mo = new MutationObserver(onChange);
    tabs.forEach((t) => mo.observe(t, { attributes: true, attributeFilter: ["class"] }));
    return () => mo.disconnect();
  }, () => (tabs.find((t) => t.classList.contains("active")) ?? tabs[0]).dataset.view);
  return (
    <SegmentedControl
      aria-label="Sections"
      items={items}
      value={active}
      onValueChange={(v) => tabs.find((t) => t.dataset.view === v)?.click()}
    />
  );
}

function labelFor(input) {
  return input.getAttribute("aria-label")
    || (input.id && document.querySelector(`label[for="${input.id}"]`)?.textContent.trim())
    || input.closest("label")?.textContent.trim()
    || input.closest(".ctrl")?.querySelector("label")?.textContent.trim()
    || "";
}

function mount(before, el, cls) {
  const host = document.createElement("span");
  host.className = cls;
  before.parentNode.insertBefore(host, before);
  createRoot(host).render(el);
}

function mirrorControls() {
  $$('label.check input[type=checkbox]').forEach((input) => {
    if (input.dataset.lg !== undefined) return;
    input.dataset.lg = "";
    const label = labelFor(input).replace(/\s+/g, " ");
    announceWrites(input, ["checked", "disabled"]);
    input.classList.add("lg-mirrored");
    // Placed first in the <label>, the switch is what the label activates,
    // so clicking the words toggles it too.
    mount(input.closest("label").firstChild, <SwitchFor input={input} label={label} />, "lg-switch-host");
  });

  $$("input[type=range]").forEach((input) => {
    if (input.dataset.lg !== undefined) return;
    input.dataset.lg = "";
    announceWrites(input, ["value", "disabled"]);
    input.classList.add("lg-mirrored");
    mount(input, <SliderFor input={input} label={labelFor(input).replace(/\s+/g, " ")} />, "lg-slider-host");
  });

  const nav = document.querySelector("nav.tabs");
  if (nav && !nav.dataset.lg) {
    nav.dataset.lg = "";
    const tabs = $$(".tab", nav);
    nav.classList.add("lg-mirrored");
    const host = document.createElement("div");
    host.className = "lg-sections";
    nav.after(host);
    createRoot(host).render(<Sections tabs={tabs} />);
  }
}

/* ──────────────────────────────────────────────────────────────── start */

function start() {
  wrapFields();
  mirrorControls();
  upgrade(document.body);

  const host = document.createElement("div");
  host.hidden = true;
  document.body.appendChild(host);
  createRoot(host).render(<Layer />);

  // Results, people, toasts and the lightbox are built later by the app.
  new MutationObserver((muts) => {
    let removed = false;
    for (const m of muts) {
      m.addedNodes.forEach(upgrade);
      if (m.removedNodes.length) removed = true;
    }
    if (removed) prune();
  }).observe(document.body, { childList: true, subtree: true });

  document.documentElement.classList.add("lg-ready");
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
else start();
