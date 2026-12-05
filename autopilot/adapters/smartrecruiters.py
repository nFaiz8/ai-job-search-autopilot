"""SmartRecruiters guest apply (oneclick-ui). Web components with open shadow roots; Playwright CSS and role
selectors pierce them. Built against a SYNTHETIC fixture: see tests/autopilot/test_smartrecruiters.py."""
import re
import time

from autopilot.adapters import register
from autopilot.adapters.base import Adapter, Park, Transient

# Anchored: never "Apply with LinkedIn/Indeed/Google" (third-party sign-in flows).
APPLY_BUTTON = re.compile(r"^\s*(i'?m interested|apply( now| for this job)?)\s*$", re.I)
ANTIBOT_RE = re.compile(r"access is temporarily restricted|we detected unusual activity", re.I)
ANTIBOT_REASON = "smartrecruiters anti-bot restriction"
ONECLICK = re.compile("oneclick-ui")

# Signature of the current step: visible headings plus visible control identities, across open shadow roots.
STEP_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const out = [];
  const walk = n => {
    if (n.nodeType === 1) {
      if (/^H[1-3]$/.test(n.tagName) && vis(n)) out.push('h:' + n.innerText.trim());
      else if (/^(INPUT|SELECT|TEXTAREA)$/.test(n.tagName) && (vis(n) || n.type === 'file'))
        out.push('c:' + n.tagName + (n.type || '') + (n.name || n.id || ''));
    }
    if (n.shadowRoot) [...n.shadowRoot.children].forEach(walk);
    [...(n.children || [])].forEach(walk);
  };
  walk(document.body);
  return out.join('|');
}
"""

# Required controls the generic dump cannot see: non-native widgets, or native controls hidden inside a visible parent.
UNLOCATED_JS = r"""
() => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const all = [];
  const walk = n => {
    if (n.nodeType === 1) all.push(n);
    if (n.shadowRoot) [...n.shadowRoot.children].forEach(walk);
    [...(n.children || [])].forEach(walk);
  };
  walk(document.body);
  const parentOf = e => e.parentElement || (e.getRootNode() && e.getRootNode().host) || null;
  const nameOf = e => {
    const lb = e.getAttribute('aria-labelledby');
    if (lb) { const t = norm(lb.split(/\s+/).map(i => { const x = all.find(a => a.id === i); return x ? x.textContent : ''; }).join(' ')); if (t) return t; }
    if (e.getAttribute('aria-label')) return norm(e.getAttribute('aria-label'));
    const w = e.closest('label'); if (w) return norm(w.textContent);
    return norm(e.name || e.id || e.getAttribute('role') || e.tagName.toLowerCase());
  };
  const out = [];
  for (const e of all) {
    const req = e.hasAttribute('required') || e.getAttribute('aria-required') === 'true';
    if (!req || e.disabled || e.getAttribute('aria-hidden') === 'true' || e.closest('[data-autopilot-skip]')) continue;
    const tag = e.tagName, type = (e.getAttribute('type') || '').toLowerCase();
    const native = ['INPUT', 'SELECT', 'TEXTAREA'].includes(tag);
    if (native && ['hidden', 'submit', 'reset', 'image', 'button'].includes(type)) continue;
    if (native) {
      if (vis(e) || type === 'file') continue;                 // the dump takes these
      const p = parentOf(e);
      if (p && vis(p)) out.push(nameOf(e));                    // hidden control inside a shown parent: dump skips it
    } else if (tag === 'BUTTON' && e.getAttribute('aria-haspopup') === 'listbox') {
      continue;                                                // the dump takes these
    } else if (vis(e)) {
      out.push(nameOf(e));                                     // custom required widget the dump cannot drive
    }
  }
  return out;
}
"""


@register
class SmartRecruiters(Adapter):
    name = "smartrecruiters"
    SUBMIT = r"role=button[name=/^\s*submit( application)?\s*$/i]"
    NEXT = r"role=button[name=/^\s*next\s*$/i]"
    # Unverified against a real success screen: the base pairs this with "form gone".
    CONFIRM_TEXT = re.compile(r"thank you for applying|application (has been )?(sent|submitted)", re.I)
    CONFIRM_URL = None
    STEP_TIMEOUT_MS = 15000
    LOAD_TIMEOUT_MS = 20000      # apply click -> oneclick-ui
    RENDER_TIMEOUT_MS = 15000    # oneclick-ui -> first visible control

    # ---- blockers ---------------------------------------------------
    def blockers(self, page) -> list:
        out = super().blockers(page)
        for fr in page.frames:
            try:
                hit = fr.get_by_text(ANTIBOT_RE).first
                if hit.count() and hit.is_visible():
                    out.append(ANTIBOT_REASON)
                    break
            except Exception:
                continue
        return out

    def _park_on_blockers(self, page) -> None:
        found = self.blockers(page)
        if found:
            raise Park(ANTIBOT_REASON if ANTIBOT_REASON in found else "; ".join(found))

    # ---- navigation -------------------------------------------------
    def open(self, page, url: str) -> None:
        super().open(page, url)
        self._park_on_blockers(page)
        if not ONECLICK.search(page.url):
            btn = page.get_by_role("button", name=APPLY_BUTTON).or_(page.get_by_role("link", name=APPLY_BUTTON))
            if not btn.count():
                raise Park("smartrecruiters apply button not found")
            btn.first.click()
            try:
                page.wait_for_url(ONECLICK, timeout=self.LOAD_TIMEOUT_MS)
            except Exception:
                self._park_on_blockers(page)
                raise Transient("smartrecruiters oneclick-ui did not load") from None
        page.wait_for_timeout(1500)
        self._park_on_blockers(page)
        try:
            page.locator("input:not([type=hidden]), textarea, select").first.wait_for(state="visible", timeout=self.RENDER_TIMEOUT_MS)
        except Exception:
            self._park_on_blockers(page)
            raise Transient("smartrecruiters form did not render") from None

    def is_final(self, page) -> bool:
        return page.locator(self.SUBMIT).first.is_visible()

    def next_page(self, page) -> None:
        nxt = page.locator(self.NEXT).first
        if not nxt.is_visible():
            raise Park("smartrecruiters next button not found")
        before = page.evaluate(STEP_JS)
        nxt.click()
        deadline = time.monotonic() + self.STEP_TIMEOUT_MS / 1000
        while True:
            page.wait_for_timeout(250)
            errs = self.field_errors(page)
            if errs:
                raise Park("smartrecruiters validation error after Next: " + "; ".join(errs[:3]))
            if page.evaluate(STEP_JS) != before:
                break
            if time.monotonic() >= deadline:
                raise Park("smartrecruiters step did not advance")
        page.wait_for_timeout(500)
        errs = self.field_errors(page)
        if errs:
            raise Park("smartrecruiters validation error after Next: " + "; ".join(errs[:3]))

    # ---- reading ----------------------------------------------------
    def augment(self, page, fields: list) -> list:
        missing = page.evaluate(UNLOCATED_JS)
        if missing:
            raise Park("smartrecruiters required field not driveable: " + "; ".join(missing[:3]))
        return super().augment(page, fields)
