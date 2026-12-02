"""Shared browser-automation JavaScript payloads (GTK-free).

Used by both the in-app WebKitGTK ``BrowserPane`` (in the isolated ``"helios"``
script world) and the fast CDP external-browser bridge so agents get identical
``@e`` element refs, Shadow DOM / iframe piercing, realistic event sequences,
and an animated Helios phantom cursor in both environments.
"""

from __future__ import annotations

import json

# Page-world startup capture: intercepts console.*, uncaught errors,
# unhandled rejections, and lightweight fetch/XHR telemetry.
CONSOLE_AND_NETWORK_CAPTURE = r"""(() => {
  if (!window.__heliosConsole) {
    const log = window.__heliosConsole = [];
    const push = (level, args) => {
      try {
        const text = Array.from(args).map(a => {
          if (typeof a === "string") return a;
          try { return JSON.stringify(a); } catch (e) { return String(a); }
        }).join(" ").slice(0, 2000);
        log.push({level, text, time: Date.now()});
        if (log.length > 200) log.shift();
      } catch (e) {}
    };
    for (const level of ["log", "info", "warn", "error", "debug"]) {
      const original = console[level];
      console[level] = function (...args) { push(level, args); return original.apply(this, args); };
    }
    addEventListener("error", e => push("error", [`${e.message} (${e.filename || ""}:${e.lineno || 0})`]));
    addEventListener("unhandledrejection", e => push("error", ["Unhandled rejection: " + ((e.reason && e.reason.message) || e.reason)]));
  }
  if (!window.__heliosNetwork) {
    const net = window.__heliosNetwork = [];
    const record = (entry) => {
      try {
        net.push(entry);
        if (net.length > 100) net.shift();
      } catch (e) {}
    };
    if (typeof window.fetch === "function") {
      const origFetch = window.fetch;
      window.fetch = function (...args) {
        const start = Date.now();
        const req = args[0];
        const url = typeof req === "string" ? req : (req && req.url) || "";
        const method = ((args[1] && args[1].method) || (req && req.method) || "GET").toUpperCase();
        return origFetch.apply(this, args).then(
          res => {
            record({kind: "fetch", method, url: String(url).slice(0, 500), status: res.status, ok: res.ok, ms: Date.now() - start, time: start});
            return res;
          },
          err => {
            record({kind: "fetch", method, url: String(url).slice(0, 500), status: 0, ok: false, error: String(err).slice(0, 200), ms: Date.now() - start, time: start});
            throw err;
          }
        );
      };
    }
    if (typeof window.XMLHttpRequest === "function") {
      const origOpen = XMLHttpRequest.prototype.open;
      const origSend = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.open = function (method, url, ...rest) {
        this.__heliosNet = {method: String(method || "GET").toUpperCase(), url: String(url || "").slice(0, 500)};
        return origOpen.call(this, method, url, ...rest);
      };
      XMLHttpRequest.prototype.send = function (...args) {
        const meta = this.__heliosNet || {method: "GET", url: ""};
        const start = Date.now();
        this.addEventListener("loadend", () => {
          record({kind: "xhr", method: meta.method, url: meta.url, status: this.status, ok: this.status >= 200 && this.status < 400, ms: Date.now() - start, time: start});
        }, {once: true});
        return origSend.apply(this, args);
      };
    }
  }
})();"""

# Shared helper runtime installed lazily inside the isolated world (or CDP).
# Provides Shadow DOM + same-origin iframe traversal, `@e` ref storage, and
# the animated Helios phantom cursor + target highlight + click ripple overlay.
_RUNTIME_HELPER = r"""
const __H = (() => {
  if (window.__heliosRuntime) return window.__heliosRuntime;

  const refs = new Map();
  let lastPos = {x: Math.round((window.innerWidth || 800) * 0.5), y: Math.round((window.innerHeight || 600) * 0.25)};
  let fadeTimer = 0;

  function ensureOverlay() {
    let host = document.getElementById("__helios_phantom_host");
    if (host && host.__hApi) return host.__hApi;
    if (host) {
      const lx = parseFloat(host.dataset.hx || "");
      const ly = parseFloat(host.dataset.hy || "");
      if (Number.isFinite(lx) && Number.isFinite(ly)) lastPos = {x: lx, y: ly};
      host.remove();
    }
    host = document.createElement("div");
    host.id = "__helios_phantom_host";
    host.setAttribute("aria-hidden", "true");
    host.style.cssText = "position:fixed;inset:0;pointer-events:none;z-index:2147483647;overflow:hidden;";
    const shadow = host.attachShadow({mode: "closed"});
    const style = document.createElement("style");
    style.textContent = `
      :host { all: initial; }
      .wrap { position: fixed; inset: 0; pointer-events: none; font-family: system-ui, -apple-system, sans-serif; }
      .box {
        position: fixed; left: 0; top: 0; width: 0; height: 0; opacity: 0;
        border: 2px solid #E85D2A; border-radius: 6px;
        background: rgba(232, 93, 42, 0.13);
        box-shadow: 0 0 0 3px rgba(232, 93, 42, 0.18);
        transition: opacity 150ms ease, transform 160ms cubic-bezier(0.22, 1, 0.36, 1), width 160ms cubic-bezier(0.22, 1, 0.36, 1), height 160ms cubic-bezier(0.22, 1, 0.36, 1);
      }
      .cursor {
        position: fixed; left: 0; top: 0; opacity: 0;
        transform: translate3d(-100px, -100px, 0);
        transition: transform 170ms cubic-bezier(0.22, 1, 0.36, 1), opacity 220ms ease;
        filter: drop-shadow(0 2px 6px rgba(0, 0, 0, 0.32));
        will-change: transform, opacity;
      }
      .cursor.visible { opacity: 1; }
      .tag {
        position: absolute; left: 17px; top: 17px;
        background: #E85D2A; color: #FFFFFF;
        font-size: 11px; font-weight: 600; line-height: 1;
        padding: 3px 7px; border-radius: 999px; white-space: nowrap;
        box-shadow: 0 2px 6px rgba(0, 0, 0, 0.24);
        letter-spacing: 0.01em;
      }
      .ripple {
        position: fixed; left: 0; top: 0; width: 28px; height: 28px;
        margin-left: -14px; margin-top: -14px; border-radius: 50%;
        border: 2.5px solid #E85D2A; background: rgba(232, 93, 42, 0.25);
        opacity: 0; pointer-events: none;
      }
      .ripple.pop {
        animation: h-ripple 380ms cubic-bezier(0.16, 1, 0.3, 1) forwards;
      }
      @keyframes h-ripple {
        0% { transform: translate3d(var(--rx), var(--ry), 0) scale(0.25); opacity: 0.95; }
        100% { transform: translate3d(var(--rx), var(--ry), 0) scale(2.1); opacity: 0; }
      }
      .marks { position: fixed; inset: 0; pointer-events: none; }
      .mark {
        position: fixed; background: #1E1E24; color: #FFFFFF;
        border: 1.5px solid #E85D2A; border-radius: 4px;
        font-size: 10px; font-weight: 700; line-height: 1;
        padding: 2px 4px; box-shadow: 0 1px 4px rgba(0,0,0,0.35);
      }
      @media (prefers-reduced-motion: reduce) {
        .box, .cursor { transition: none !important; }
        .ripple.pop { animation: none !important; opacity: 0 !important; }
      }
    `;
    const wrap = document.createElement("div");
    wrap.className = "wrap";
    const box = document.createElement("div");
    box.className = "box";
    const ripple = document.createElement("div");
    ripple.className = "ripple";
    const marks = document.createElement("div");
    marks.className = "marks";
    const cursor = document.createElement("div");
    cursor.className = "cursor";
    cursor.innerHTML = `<svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M4.5 3.2L19.2 11.4L12.6 13.1L9.8 19.6L4.5 3.2Z" fill="#E85D2A" stroke="#FFFFFF" stroke-width="1.8" stroke-linejoin="round"/></svg><span class="tag">Helios</span>`;
    const tag = cursor.querySelector(".tag");
    wrap.append(marks, box, ripple, cursor);
    shadow.append(style, wrap);
    (document.documentElement || document.body).appendChild(host);

    const api = {
      move(x, y, label, rect, clickPulse) {
        if (!Number.isFinite(x) || !Number.isFinite(y)) return;
        const cx = Math.max(2, Math.min((window.innerWidth || 1280) - 2, Math.round(x)));
        const cy = Math.max(2, Math.min((window.innerHeight || 800) - 2, Math.round(y)));
        cursor.style.transform = `translate3d(${lastPos.x}px, ${lastPos.y}px, 0)`;
        cursor.classList.add("visible");
        tag.textContent = label || "Helios";
        requestAnimationFrame(() => {
          cursor.style.transform = `translate3d(${cx}px, ${cy}px, 0)`;
        });
        lastPos = {x: cx, y: cy};
        host.dataset.hx = String(cx);
        host.dataset.hy = String(cy);
        if (rect && rect.width > 0 && rect.height > 0) {
          box.style.transform = `translate3d(${Math.round(rect.left)}px, ${Math.round(rect.top)}px, 0)`;
          box.style.width = `${Math.round(rect.width)}px`;
          box.style.height = `${Math.round(rect.height)}px`;
          box.style.opacity = "1";
        } else {
          box.style.opacity = "0";
        }
        if (clickPulse) {
          ripple.classList.remove("pop");
          ripple.style.setProperty("--rx", `${cx}px`);
          ripple.style.setProperty("--ry", `${cy}px`);
          void ripple.offsetWidth;
          ripple.classList.add("pop");
        }
        clearTimeout(fadeTimer);
        fadeTimer = setTimeout(() => {
          cursor.classList.remove("visible");
          box.style.opacity = "0";
        }, 2800);
      },
      showMarks(items) {
        marks.innerHTML = "";
        for (const it of items) {
          const [x, y] = it.rect;
          if (x < -10 || y < -10 || x > (window.innerWidth || 2000) || y > (window.innerHeight || 2000)) continue;
          const badge = document.createElement("div");
          badge.className = "mark";
          badge.textContent = it.ref;
          badge.style.left = `${Math.max(2, Math.round(x))}px`;
          badge.style.top = `${Math.max(2, Math.round(y - 12))}px`;
          marks.appendChild(badge);
        }
      },
      clearMarks() { marks.innerHTML = ""; },
    };
    host.__hApi = api;
    return api;
  }

  function* walkRoots(root, ox, oy) {
    yield {root, ox, oy};
    const all = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (const el of all) {
      if (el.id === "__helios_phantom_host") continue;
      if (el.shadowRoot) {
        yield* walkRoots(el.shadowRoot, ox, oy);
      }
      if (el.tagName === "IFRAME") {
        try {
          const doc = el.contentDocument;
          if (doc) {
            const r = el.getBoundingClientRect();
            yield* walkRoots(doc, ox + r.left, oy + r.top);
          }
        } catch (e) {}
      }
    }
  }

  function queryDeep(selector) {
    for (const {root, ox, oy} of walkRoots(document, 0, 0)) {
      try {
        const hit = root.querySelector(selector);
        if (hit) return {el: hit, ox, oy};
      } catch (e) {
        return {error: "Bad selector: " + e.message};
      }
    }
    return null;
  }

  function elemLabel(el) {
    const aria = el.getAttribute && (el.getAttribute("aria-label") || el.getAttribute("title") || el.getAttribute("placeholder"));
    if (aria && aria.trim()) return aria.trim().slice(0, 120);
    const lblId = el.getAttribute && el.getAttribute("aria-labelledby");
    if (lblId) {
      const parts = lblId.split(/\s+/).map(id => {
        const n = (el.getRootNode() || document).getElementById ? (el.getRootNode() || document).getElementById(id) : document.getElementById(id);
        return n ? (n.innerText || n.textContent || "").trim() : "";
      }).filter(Boolean);
      if (parts.length) return parts.join(" ").slice(0, 120);
    }
    if (el.tagName === "INPUT" && (el.type === "submit" || el.type === "button" || el.type === "reset")) {
      return (el.value || "").trim().slice(0, 120);
    }
    if (el.labels && el.labels.length) {
      const txt = Array.from(el.labels).map(l => (l.innerText || l.textContent || "").trim()).filter(Boolean).join(" ");
      if (txt) return txt.slice(0, 120);
    }
    const raw = (el.innerText || el.textContent || el.value || "").replace(/\s+/g, " ").trim();
    return raw.slice(0, 120);
  }

  function elemRole(el) {
    const explicit = el.getAttribute && el.getAttribute("role");
    if (explicit) return explicit;
    const tag = (el.tagName || "").toLowerCase();
    if (tag === "a" && el.hasAttribute("href")) return "link";
    if (tag === "button") return "button";
    if (tag === "select") return "combobox";
    if (tag === "textarea") return "textbox";
    if (tag === "summary") return "button";
    if (tag === "input") {
      const t = (el.type || "text").toLowerCase();
      if (t === "checkbox") return "checkbox";
      if (t === "radio") return "radio";
      if (t === "submit" || t === "button" || t === "reset") return "button";
      if (t === "search") return "searchbox";
      if (t === "range") return "slider";
      return "textbox";
    }
    if (el.isContentEditable) return "textbox";
    return tag;
  }

  const INTERACTIVE = [
    "a[href]", "button", "input:not([type=hidden])", "textarea", "select", "summary",
    "[role=button]", "[role=link]", "[role=tab]", "[role=menuitem]", "[role=option]",
    "[role=checkbox]", "[role=switch]", "[role=radio]", "[role=textbox]", "[role=combobox]",
    "[role=searchbox]", "[role=slider]", "[contenteditable=true]", "[contenteditable='']",
    "[onclick]", "label"
  ].join(",");

  function isVisible(el, ox, oy) {
    const style = (el.ownerDocument.defaultView || window).getComputedStyle(el);
    if (!style || style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity || "1") === 0) return null;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return null;
    return {left: r.left + ox, top: r.top + oy, width: r.width, height: r.height};
  }

  function resolveTarget(ref, selector, text, x, y) {
    if (ref) {
      const clean = String(ref).replace(/^@/, "");
      let rec = refs.get(clean);
      if (!rec || !rec.el || !rec.el.isConnected) {
        const safe = clean.replace(/[^a-zA-Z0-9_-]/g, "");
        const hit = safe ? queryDeep(`[data-helios-ref="${safe}"]`) : null;
        if (hit && hit.el && hit.el.isConnected) {
          rec = {el: hit.el, ox: hit.ox || 0, oy: hit.oy || 0};
          refs.set(clean, rec);
        }
      }
      if (!rec || !rec.el || !rec.el.isConnected) {
        return {error: `Ref ${ref} is stale or unknown; call browser_snapshot again.`};
      }
      const r = rec.el.getBoundingClientRect();
      return {el: rec.el, ox: rec.ox || 0, oy: rec.oy || 0, rect: {left: r.left + (rec.ox || 0), top: r.top + (rec.oy || 0), width: r.width, height: r.height}};
    }
    if (selector) {
      const hit = queryDeep(selector);
      if (!hit) return {error: `No element matched selector: ${selector}`};
      if (hit.error) return hit;
      const r = hit.el.getBoundingClientRect();
      return {el: hit.el, ox: hit.ox, oy: hit.oy, rect: {left: r.left + hit.ox, top: r.top + hit.oy, width: r.width, height: r.height}};
    }
    if (text) {
      const needle = String(text).toLowerCase().trim();
      let partial = null;
      for (const {root, ox, oy} of walkRoots(document, 0, 0)) {
        const nodes = root.querySelectorAll ? root.querySelectorAll(INTERACTIVE) : [];
        for (const el of nodes) {
          const rect = isVisible(el, ox, oy);
          if (!rect) continue;
          const lbl = elemLabel(el).toLowerCase();
          if (!lbl) continue;
          if (lbl === needle) return {el, ox, oy, rect};
          if (!partial && lbl.includes(needle)) partial = {el, ox, oy, rect};
        }
      }
      if (partial) return partial;
      return {error: `No visible interactive element matched text: ${text}`};
    }
    if (Number.isFinite(x) && Number.isFinite(y)) {
      const el = document.elementFromPoint(x, y);
      if (!el) return {error: `No element at (${x}, ${y}).`};
      const r = el.getBoundingClientRect();
      return {el, ox: 0, oy: 0, rect: {left: r.left, top: r.top, width: r.width, height: r.height}, px: x, py: y};
    }
    return {error: "Provide ref, selector, text, or (x, y) coordinates."};
  }

  function snapshot(maxElements, annotate) {
    refs.clear();
    for (const {root} of walkRoots(document, 0, 0)) {
      if (!root.querySelectorAll) continue;
      for (const old of root.querySelectorAll("[data-helios-ref]")) {
        old.removeAttribute("data-helios-ref");
      }
    }
    const vw = window.innerWidth || 1280, vh = window.innerHeight || 800;
    const found = [];
    const seen = new Set();
    for (const {root, ox, oy} of walkRoots(document, 0, 0)) {
      const nodes = root.querySelectorAll ? root.querySelectorAll(INTERACTIVE) : [];
      for (const el of nodes) {
        if (seen.has(el)) continue;
        seen.add(el);
        const rect = isVisible(el, ox, oy);
        if (!rect) continue;
        const inView = rect.top + rect.height >= 0 && rect.top <= vh && rect.left + rect.width >= 0 && rect.left <= vw;
        found.push({el, ox, oy, rect, inView});
      }
    }
    found.sort((a, b) => (b.inView - a.inView) || (a.rect.top - b.rect.top) || (a.rect.left - b.rect.left));
    const cap = Math.max(1, Math.min(300, maxElements || 120));
    const elements = [];
    let idx = 1;
    for (const item of found.slice(0, cap)) {
      const ref = `e${idx++}`;
      refs.set(ref, {el: item.el, ox: item.ox, oy: item.oy});
      try { item.el.setAttribute("data-helios-ref", ref); } catch (e) {}
      const el = item.el;
      const entry = {
        ref,
        tag: (el.tagName || "").toLowerCase(),
        role: elemRole(el),
        name: elemLabel(el),
        rect: [Math.round(item.rect.left), Math.round(item.rect.top), Math.round(item.rect.width), Math.round(item.rect.height)],
        visible: item.inView,
      };
      if (el.tagName === "INPUT" && el.type) entry.type = el.type;
      if ("value" in el && el.tagName !== "BUTTON" && el.tagName !== "LI" && el.type !== "password") {
        const v = String(el.value || "");
        if (v) entry.value = v.slice(0, 120);
      }
      if (el.type === "checkbox" || el.type === "radio") entry.checked = Boolean(el.checked);
      if (el.hasAttribute && el.hasAttribute("aria-expanded")) entry.expanded = el.getAttribute("aria-expanded") === "true";
      if (el.disabled || (el.getAttribute && el.getAttribute("aria-disabled") === "true")) entry.disabled = true;
      if (el.tagName === "A" && el.href) entry.href = String(el.href).slice(0, 240);
      elements.push(entry);
    }
    if (annotate) {
      ensureOverlay().showMarks(elements.filter(e => e.visible));
    } else {
      const host = document.getElementById("__helios_phantom_host");
      if (host && host.__hApi) host.__hApi.clearMarks();
    }
    return {
      ok: true,
      title: document.title || "",
      url: location.href,
      viewport: {w: vw, h: vh, scrollX: Math.round(window.scrollX || 0), scrollY: Math.round(window.scrollY || 0), scrollH: Math.round((document.documentElement && document.documentElement.scrollHeight) || 0)},
      elements,
      total_found: found.length,
    };
  }

  const runtime = {refs, ensureOverlay, resolveTarget, elemLabel, snapshot};
  window.__heliosRuntime = runtime;
  return runtime;
})();
"""


def read_script() -> str:
    return (
        "JSON.stringify({title: document.title, url: location.href,"
        " text: document.body ? document.body.innerText : ''})"
    )


def snapshot_script(*, max_elements: int = 120, include_text: bool = False, annotate: bool = False) -> str:
    return (
        "(() => {"
        + _RUNTIME_HELPER
        + f"const res = __H.snapshot({int(max_elements)}, {json.dumps(bool(annotate))});"
        + (
            "res.text = (document.body ? document.body.innerText : '').slice(0, 8000);"
            if include_text else ""
        )
        + "return JSON.stringify(res);})()"
    )


def clear_marks_script() -> str:
    return (
        "(() => { const h = document.getElementById('__helios_phantom_host');"
        " if (h && h.__hApi) h.__hApi.clearMarks(); return 'ok'; })()"
    )


def click_script(
    *,
    ref: str = "",
    selector: str = "",
    text: str = "",
    x: float | None = None,
    y: float | None = None,
    button: str = "left",
    double_click: bool = False,
    phantom: bool = True,
) -> str:
    btn_code = {"left": 0, "middle": 1, "right": 2}.get(button, 0)
    return (
        "(() => {"
        + _RUNTIME_HELPER
        + f"const t = __H.resolveTarget({json.dumps(ref)}, {json.dumps(selector)}, {json.dumps(text)}, {json.dumps(x)}, {json.dumps(y)});"
        + r"""
  if (t.error) return JSON.stringify({ok: false, error: t.error});
  const el = t.el;
  if (el.scrollIntoView) el.scrollIntoView({block: "center", inline: "center", behavior: "instant"});
  const r = el.getBoundingClientRect();
  const rect = {left: r.left + (t.ox || 0), top: r.top + (t.oy || 0), width: r.width, height: r.height};
  const cx = Number.isFinite(t.px) ? t.px : (rect.left + rect.width / 2);
  const cy = Number.isFinite(t.py) ? t.py : (rect.top + rect.height / 2);
  const label = __H.elemLabel(el);
"""
        + f"const phantom = {json.dumps(bool(phantom))}; const btn = {btn_code}; const dbl = {json.dumps(bool(double_click))};"
        + r"""
  if (phantom) {
    __H.ensureOverlay().move(cx, cy, dbl ? "Double-click" : (btn === 2 ? "Right-click" : "Click"), rect, true);
  }
  const win = el.ownerDocument.defaultView || window;
  const evOpts = {bubbles: true, cancelable: true, view: win, clientX: cx - (t.ox || 0), clientY: cy - (t.oy || 0), button: btn, buttons: btn === 2 ? 2 : 1};
  try {
    el.dispatchEvent(new PointerEvent("pointerover", evOpts));
    el.dispatchEvent(new MouseEvent("mouseover", evOpts));
    el.dispatchEvent(new PointerEvent("pointermove", evOpts));
    el.dispatchEvent(new MouseEvent("mousemove", evOpts));
    el.dispatchEvent(new PointerEvent("pointerdown", evOpts));
    el.dispatchEvent(new MouseEvent("mousedown", evOpts));
    if (el.focus) el.focus({preventScroll: true});
    el.dispatchEvent(new PointerEvent("pointerup", evOpts));
    el.dispatchEvent(new MouseEvent("mouseup", evOpts));
    if (btn === 2) {
      el.dispatchEvent(new MouseEvent("contextmenu", evOpts));
    } else if (typeof el.click === "function") {
      el.click();
    } else {
      el.dispatchEvent(new MouseEvent("click", evOpts));
    }
    if (dbl) {
      el.dispatchEvent(new MouseEvent("dblclick", {...evOpts, detail: 2}));
    }
  } catch (e) {
    if (typeof el.click === "function") el.click();
  }
  return JSON.stringify({
    ok: true,
    element: (el.tagName || "").toLowerCase() + (el.id ? "#" + el.id : ""),
    text: label.slice(0, 80),
    point: [Math.round(cx), Math.round(cy)],
  });
})()"""
    )


def hover_script(
    *,
    ref: str = "",
    selector: str = "",
    text: str = "",
    x: float | None = None,
    y: float | None = None,
    phantom: bool = True,
) -> str:
    return (
        "(() => {"
        + _RUNTIME_HELPER
        + f"const t = __H.resolveTarget({json.dumps(ref)}, {json.dumps(selector)}, {json.dumps(text)}, {json.dumps(x)}, {json.dumps(y)});"
        + f"const phantom = {json.dumps(bool(phantom))};"
        + r"""
  if (t.error) return JSON.stringify({ok: false, error: t.error});
  const el = t.el;
  if (el.scrollIntoView) el.scrollIntoView({block: "center", inline: "center", behavior: "instant"});
  const r = el.getBoundingClientRect();
  const rect = {left: r.left + (t.ox || 0), top: r.top + (t.oy || 0), width: r.width, height: r.height};
  const cx = Number.isFinite(t.px) ? t.px : (rect.left + rect.width / 2);
  const cy = Number.isFinite(t.py) ? t.py : (rect.top + rect.height / 2);
  if (phantom) __H.ensureOverlay().move(cx, cy, "Hover", rect, false);
  const win = el.ownerDocument.defaultView || window;
  const evOpts = {bubbles: true, cancelable: true, view: win, clientX: cx - (t.ox || 0), clientY: cy - (t.oy || 0)};
  el.dispatchEvent(new PointerEvent("pointerover", evOpts));
  el.dispatchEvent(new PointerEvent("pointerenter", {...evOpts, bubbles: false}));
  el.dispatchEvent(new MouseEvent("mouseover", evOpts));
  el.dispatchEvent(new MouseEvent("mouseenter", {...evOpts, bubbles: false}));
  el.dispatchEvent(new MouseEvent("mousemove", evOpts));
  return JSON.stringify({ok: true, element: (el.tagName || "").toLowerCase() + (el.id ? "#" + el.id : ""), text: __H.elemLabel(el).slice(0, 80), point: [Math.round(cx), Math.round(cy)]});
})()"""
    )


def type_script(
    *,
    ref: str = "",
    selector: str = "",
    text: str = "",
    clear: bool = True,
    submit: bool = False,
    phantom: bool = True,
) -> str:
    return (
        "(() => {"
        + _RUNTIME_HELPER
        + f"const ref = {json.dumps(ref)}, selector = {json.dumps(selector)}, value = {json.dumps(text)}, clear = {json.dumps(bool(clear))}, submit = {json.dumps(bool(submit))}, phantom = {json.dumps(bool(phantom))};"
        + r"""
  let el = null, ox = 0, oy = 0;
  if (ref || selector) {
    const t = __H.resolveTarget(ref, selector, "", null, null);
    if (t.error) return JSON.stringify({ok: false, error: t.error});
    el = t.el; ox = t.ox || 0; oy = t.oy || 0;
  } else {
    el = document.activeElement;
  }
  if (!el || el === document.body) return JSON.stringify({ok: false, error: "No input element matched or focused."});
  if (el.scrollIntoView) el.scrollIntoView({block: "center", inline: "center", behavior: "instant"});
  const r = el.getBoundingClientRect();
  const rect = {left: r.left + ox, top: r.top + oy, width: r.width, height: r.height};
  if (phantom) __H.ensureOverlay().move(rect.left + rect.width / 2, rect.top + rect.height / 2, "Type", rect, false);
  el.focus();
  if (el instanceof HTMLSelectElement) {
    const opt = Array.from(el.options).find(o => o.value === value || o.text.trim() === value);
    if (!opt) return JSON.stringify({ok: false, error: "No matching <select> option; use browser_select."});
    el.value = opt.value;
  } else if (el.isContentEditable) {
    if (clear) {
      el.textContent = value;
    } else {
      el.textContent = (el.textContent || "") + value;
    }
  } else {
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
    const nextVal = clear ? value : (String(el.value || "") + value);
    if (descriptor && descriptor.set) descriptor.set.call(el, nextVal); else el.value = nextVal;
  }
  try {
    el.dispatchEvent(new InputEvent("input", {bubbles: true, data: value, inputType: "insertText"}));
  } catch (e) {
    el.dispatchEvent(new Event("input", {bubbles: true}));
  }
  el.dispatchEvent(new Event("change", {bubbles: true}));
  if (submit) {
    if (el.form && el.form.requestSubmit) el.form.requestSubmit();
    else for (const type of ["keydown", "keypress", "keyup"])
      el.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter", keyCode: 13, bubbles: true}));
  }
  return JSON.stringify({ok: true, element: (el.tagName || "").toLowerCase() + (el.id ? "#" + el.id : "")});
})()"""
    )


def select_script(
    *,
    ref: str = "",
    selector: str = "",
    value: str | None = None,
    label: str | None = None,
    phantom: bool = True,
) -> str:
    return (
        "(() => {"
        + _RUNTIME_HELPER
        + f"const t = __H.resolveTarget({json.dumps(ref)}, {json.dumps(selector)}, '', null, null);"
        + f"const wantVal = {json.dumps(value)}, wantLbl = {json.dumps(label)}, phantom = {json.dumps(bool(phantom))};"
        + r"""
  if (t.error) return JSON.stringify({ok: false, error: t.error});
  const el = t.el;
  if (!(el instanceof HTMLSelectElement)) return JSON.stringify({ok: false, error: "Target is not a <select> element."});
  if (el.scrollIntoView) el.scrollIntoView({block: "center", behavior: "instant"});
  const r = el.getBoundingClientRect();
  const rect = {left: r.left + (t.ox || 0), top: r.top + (t.oy || 0), width: r.width, height: r.height};
  if (phantom) __H.ensureOverlay().move(rect.left + rect.width / 2, rect.top + rect.height / 2, "Select", rect, true);
  const opts = Array.from(el.options);
  let match = null;
  if (wantVal !== null) match = opts.find(o => o.value === wantVal);
  if (!match && wantLbl !== null) {
    const low = wantLbl.toLowerCase().trim();
    match = opts.find(o => o.text.trim().toLowerCase() === low) || opts.find(o => o.text.trim().toLowerCase().includes(low));
  }
  if (!match) return JSON.stringify({ok: false, error: "No matching option found.", options: opts.map(o => ({value: o.value, label: o.text.trim()}))});
  el.value = match.value;
  el.dispatchEvent(new Event("input", {bubbles: true}));
  el.dispatchEvent(new Event("change", {bubbles: true}));
  return JSON.stringify({ok: true, value: match.value, label: match.text.trim()});
})()"""
    )


def scroll_script(
    *,
    ref: str = "",
    selector: str = "",
    direction: str = "down",
    amount: int = 500,
    to: str = "",
    phantom: bool = True,
) -> str:
    return (
        "(() => {"
        + _RUNTIME_HELPER
        + f"const ref = {json.dumps(ref)}, selector = {json.dumps(selector)}, dir = {json.dumps(direction)}, amount = {int(amount)}, to = {json.dumps(to)}, phantom = {json.dumps(bool(phantom))};"
        + r"""
  let target = null;
  if (ref || selector) {
    const t = __H.resolveTarget(ref, selector, "", null, null);
    if (t.error) return JSON.stringify({ok: false, error: t.error});
    target = t.el;
    if (!to && !dir) {
      target.scrollIntoView({block: "center", behavior: "instant"});
      const r = target.getBoundingClientRect();
      if (phantom) __H.ensureOverlay().move(r.left + r.width / 2, r.top + r.height / 2, "Scroll", r, false);
      return JSON.stringify({ok: true, scrollX: Math.round(window.scrollX), scrollY: Math.round(window.scrollY)});
    }
  }
  const scroller = target || document.scrollingElement || document.documentElement;
  if (to === "top") scroller.scrollTop = 0;
  else if (to === "bottom") scroller.scrollTop = scroller.scrollHeight;
  else {
    const dx = dir === "right" ? amount : (dir === "left" ? -amount : 0);
    const dy = dir === "down" ? amount : (dir === "up" ? -amount : 0);
    scroller.scrollBy({left: dx, top: dy, behavior: "instant"});
  }
  if (phantom) {
    __H.ensureOverlay().move((window.innerWidth || 800) * 0.5, (window.innerHeight || 600) * 0.5, `Scroll ${to || dir}`, null, false);
  }
  return JSON.stringify({ok: true, scrollX: Math.round(scroller.scrollLeft || window.scrollX || 0), scrollY: Math.round(scroller.scrollTop || window.scrollY || 0), scrollHeight: Math.round(scroller.scrollHeight || 0)});
})()"""
    )


def press_key_script(
    *,
    key: str,
    ref: str = "",
    selector: str = "",
    modifiers: list[str] | None = None,
) -> str:
    mods = [str(m).lower() for m in (modifiers or [])]
    return (
        "(() => {"
        + _RUNTIME_HELPER
        + f"const keySpec = {json.dumps(key)}, ref = {json.dumps(ref)}, selector = {json.dumps(selector)}, mods = {json.dumps(mods)};"
        + r"""
  let el = document.activeElement || document.body;
  if (ref || selector) {
    const t = __H.resolveTarget(ref, selector, "", null, null);
    if (t.error) return JSON.stringify({ok: false, error: t.error});
    el = t.el;
    if (el.focus) el.focus({preventScroll: true});
  }
  const parts = String(keySpec).split("+");
  const mainKey = parts.pop();
  const allMods = new Set([...mods, ...parts.map(p => p.toLowerCase())]);
  const opts = {
    key: mainKey,
    code: mainKey.length === 1 ? "Key" + mainKey.toUpperCase() : mainKey,
    ctrlKey: allMods.has("ctrl") || allMods.has("control"),
    shiftKey: allMods.has("shift"),
    altKey: allMods.has("alt"),
    metaKey: allMods.has("meta") || allMods.has("cmd") || allMods.has("super"),
    bubbles: true,
    cancelable: true,
  };
  el.dispatchEvent(new KeyboardEvent("keydown", opts));
  el.dispatchEvent(new KeyboardEvent("keypress", opts));
  if (mainKey === "Enter" && el.form && el.form.requestSubmit && !opts.shiftKey) {
    try { el.form.requestSubmit(); } catch (e) {}
  }
  el.dispatchEvent(new KeyboardEvent("keyup", opts));
  return JSON.stringify({ok: true, key: keySpec, target: (el.tagName || "").toLowerCase()});
})()"""
    )


def wait_check_script(
    *,
    selector: str = "",
    text: str = "",
    text_gone: str = "",
    url_contains: str = "",
) -> str:
    return (
        "(() => {"
        + _RUNTIME_HELPER
        + f"const sel = {json.dumps(selector)}, txt = {json.dumps(text)}, gone = {json.dumps(text_gone)}, urlPart = {json.dumps(url_contains)};"
        + r"""
  let matched = true;
  if (sel) {
    const hit = __H.resolveTarget("", sel, "", null, null);
    if (hit.error) matched = false;
  }
  const body = (document.body ? document.body.innerText : "") || "";
  if (matched && txt && !body.includes(txt)) matched = false;
  if (matched && gone && body.includes(gone)) matched = false;
  if (matched && urlPart && !String(location.href || "").includes(urlPart)) matched = false;
  return JSON.stringify({matched, url: location.href, title: document.title || ""});
})()"""
    )


def eval_script(expression: str) -> str:
    return (
        "(() => {"
        "  try {"
        f"    const __v = (0, eval)({json.dumps('(' + expression + ')')});"
        "    let out;"
        "    try { out = __v === undefined ? null : JSON.parse(JSON.stringify(__v)); }"
        "    catch (e) { out = String(__v); }"
        "    return JSON.stringify({ok: true, value: out});"
        "  } catch (e) {"
        "    return JSON.stringify({ok: false, error: String((e && e.message) || e)});"
        "  }"
        "})()"
    )
