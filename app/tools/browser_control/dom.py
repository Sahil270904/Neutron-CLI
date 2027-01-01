"""Accessibility / interactive DOM serializer for the browser tools.

Produces a compact snapshot of what a user can see and interact with, without
sending megabytes of raw HTML to the LLM. Visible interactive elements (links,
buttons, inputs, selects, textareas, ARIA widgets) get a temporary
``data-neutron-id`` attribute (``n1``, ``n2``, ...) so later ``browser_click``
/ ``browser_type`` calls can target them by ref.
"""

from __future__ import annotations

from typing import Any

_INTERACTIVE_JS = r"""
(maxElements) => {
  const SELECTOR = [
    'a[href]', 'button', 'input', 'textarea', 'select',
    '[role="button"]', '[role="link"]', '[role="textbox"]', '[role="searchbox"]',
    '[role="combobox"]', '[role="checkbox"]', '[role="radio"]', '[role="tab"]',
    '[role="menuitem"]', '[role="option"]', '[contenteditable="true"]',
    '[onclick]', '[tabindex]:not([tabindex="-1"])'
  ].join(',');

  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (!style || style.visibility === 'hidden' || style.display === 'none') return false;
    if (parseFloat(style.opacity || '1') === 0) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) return false;
    if (el.hidden || el.getAttribute('aria-hidden') === 'true') return false;
    return true;
  };

  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();

  const associatedLabel = (el) => {
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const parts = labelledBy.split(/\s+/).map(id => {
        const ref = document.getElementById(id);
        return ref ? clean(ref.innerText || ref.textContent) : '';
      }).filter(Boolean);
      if (parts.length) return clean(parts.join(' '));
    }
    if (el.id) {
      try {
        const lab = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lab) return clean(lab.innerText || lab.textContent);
      } catch (e) {}
    }
    const parentLabel = el.closest('label');
    if (parentLabel) {
      const t = clean(parentLabel.innerText || parentLabel.textContent);
      if (t) return t;
    }
    if (el.getAttribute('placeholder')) return clean(el.getAttribute('placeholder'));
    if (el.getAttribute('title')) return clean(el.getAttribute('title'));
    if (el.tagName === 'INPUT') {
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      if (['submit', 'button', 'reset'].includes(type)) return clean(el.value || type);
    }
    if (el.tagName === 'A') return clean(el.innerText || el.textContent);
    if (el.tagName === 'BUTTON') return clean(el.innerText || el.textContent);
    const text = clean(el.innerText || el.textContent);
    return text.length > 80 ? text.slice(0, 80) + '…' : text;
  };

  const roleOf = (el) => {
    const explicit = el.getAttribute('role');
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') return 'link';
    if (tag === 'button') return 'button';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'select') return 'combobox';
    if (tag === 'input') {
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      if (type === 'range') return 'slider';
      if (['button', 'submit', 'reset', 'image'].includes(type)) return 'button';
      return 'textbox';
    }
    if (el.isContentEditable) return 'textbox';
    return 'clickable';
  };

  // Drop stale refs so refs always match the latest snapshot.
  document.querySelectorAll('[data-neutron-id]').forEach(el => el.removeAttribute('data-neutron-id'));

  // Assign a fresh ref to every visible interactive element (up to a hard cap)
  // so refs stay valid even when the returned list is truncated by maxElements.
  const seen = new Set();
  const elements = [];
  let total = 0;
  for (const el of document.querySelectorAll(SELECTOR)) {
    if (seen.has(el)) continue;
    seen.add(el);
    if (!isVisible(el)) continue;
    total += 1;
    if (elements.length >= 2000) continue;
    const ref = 'n' + (elements.length + 1);
    el.setAttribute('data-neutron-id', ref);
    const tag = el.tagName.toLowerCase();
    const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : undefined;
    const item = {
      ref: ref,
      role: roleOf(el),
      label: associatedLabel(el) || '(unlabeled)',
      selector: `[data-neutron-id='${ref}']`,
      tag: tag
    };
    if (type) item.type = type;
    if (tag === 'a' && el.href) item.href = el.href;
    if (el.name) item.name = el.name;
    if (el.value !== undefined && ['textbox', 'combobox'].includes(item.role) && el.value) {
      const v = String(el.value);
      item.value = (type === 'password') ? '••••••' : (v.length > 60 ? v.slice(0, 60) + '…' : v);
    }
    if (el.disabled) item.disabled = true;
    elements.push(item);
  }

  const bodyText = clean(document.body ? (document.body.innerText || '') : '');
  return {
    title: document.title || '',
    url: location.href,
    head: bodyText.slice(0, 800),
    elements: elements.slice(0, maxElements),
    total_interactive: total
  };
}
"""


def snapshot_dom(page: Any, max_elements: int = 100) -> dict[str, Any]:
    """Return the compact interactive DOM snapshot for ``page``."""
    max_elements = max(1, min(int(max_elements), 500))
    try:
        data = page.evaluate(_INTERACTIVE_JS, max_elements)
    except Exception:
        # Pages that block JS evaluation (e.g. while navigating) still get basic info.
        data = {"title": "", "url": "", "head": "", "elements": [], "total_interactive": 0}
    elements = data.get("elements") or []
    result: dict[str, Any] = {
        "ok": True,
        "url": data.get("url") or "",
        "title": data.get("title") or "",
        "visible_text_excerpt": (data.get("head") or "")[:800],
        "elements": elements,
    }
    total = int(data.get("total_interactive") or len(elements))
    if total > len(elements):
        result["truncated"] = f"Showing {len(elements)} of {total} interactive elements."
    return result


def dom_summary_text(snapshot: dict[str, Any]) -> str:
    """Human/LLM-friendly compact text form of a snapshot (for tool results)."""
    lines = [f"Page: {snapshot.get('title') or '(no title)'} — {snapshot.get('url') or ''}"]
    excerpt = (snapshot.get("visible_text_excerpt") or "").strip()
    if excerpt:
        lines.append(f"Text: {excerpt[:400]}")
    for el in snapshot.get("elements") or []:
        extra = []
        if el.get("type"):
            extra.append(f"type={el['type']}")
        if el.get("href"):
            extra.append(f"href={el['href'][:120]}")
        if el.get("disabled"):
            extra.append("disabled")
        suffix = f" ({', '.join(extra)})" if extra else ""
        lines.append(f"[{el.get('ref')}] {el.get('role')}: {el.get('label')}{suffix}")
    if snapshot.get("truncated"):
        lines.append(str(snapshot["truncated"]))
    return "\n".join(lines)
