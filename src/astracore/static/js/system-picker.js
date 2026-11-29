// Solar-system autocomplete for the guided Home step (#392): an ARIA 1.2 combobox with a listbox popup.
// The server ranks (own area and courier pickups first, see /pi/api/home/systems); this file only shows the
// matches and handles keys. Typing a full name and pressing Continue works without ever opening the list.
// No page globals here, so node --test checks it with a small fake DOM (tests/test_system_picker.cjs).
(function (root) {
  const MIN_CHARS = 2;
  const DEBOUNCE_MS = 120;
  const KIND = {courier: 'Courier pickup', area: 'Your area'};
  const escHTML = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'})[c]);

  // Security as EVE colours it: high (0.5 and up), low (above 0.0), null (0.0 and below).
  function secClass(sec) {
    if (sec == null) return '';
    return sec >= 0.5 ? 'sec-high' : sec > 0 ? 'sec-low' : 'sec-null';
  }
  const secText = sec => sec == null ? '' : (Math.round(sec * 10) / 10).toFixed(1);

  // The name with the typed part in bold (the first case-insensitive match).
  function highlight(name, query) {
    const at = name.toLowerCase().indexOf(query.trim().toLowerCase());
    if (!query.trim() || at < 0) return escHTML(name);
    const end = at + query.trim().length;
    return escHTML(name.slice(0, at)) + '<b>' + escHTML(name.slice(at, end)) + '</b>' + escHTML(name.slice(end));
  }

  function optionHTML(row, index, query, idBase) {
    const sec = secText(row.security);
    const meta = [row.region ? escHTML(row.region) : '', KIND[row.kind] || ''].filter(Boolean).join(' · ');
    return `<li role="option" id="${idBase}-${index}" class="system-option" aria-selected="false" data-index="${index}">
      <span class="system-name">${highlight(row.name, query)}</span>
      ${sec ? `<span class="system-sec ${secClass(row.security)}" aria-label="security ${sec}">${sec}</span>` : ''}
      ${meta ? `<span class="system-meta">${meta}</span>` : ''}</li>`;
  }

  // Which option a key makes active: -1 = none (the text field itself). Returns null for keys we don't handle.
  function moveActive(active, count, key) {
    if (!count) return null;
    if (key === 'ArrowDown') return active >= count - 1 ? 0 : active + 1;
    if (key === 'ArrowUp') return active <= 0 ? count - 1 : active - 1;
    if (key === 'Home') return 0;
    if (key === 'End') return count - 1;
    return null;
  }

  const statusText = (count, query) => query.trim().length < MIN_CHARS ? ''
    : count ? `${count} system${count === 1 ? '' : 's'} found. Use the up and down arrows to choose.`
    : 'No matching system. Check the spelling, or type the full name.';

  // Wire `input` (a text field) to a listbox `list` and a polite status `status`.
  // `search(query, signal)` resolves to rows; `onPick(name)` runs after a pick fills the field.
  function attach(input, list, status, {search, onPick = () => {}, setTimer = setTimeout, clearTimer = clearTimeout} = {}) {
    const idBase = list.id || 'system-list';
    let rows = [], active = -1, open = false, timer = null, seq = 0, request = null, shownFor = '';
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-controls', idBase);
    input.setAttribute('aria-expanded', 'false');
    list.setAttribute('role', 'listbox');

    function setActive(index) {
      active = index;
      list.querySelectorAll('[role="option"]').forEach(li => {
        const on = +li.dataset.index === index;
        li.setAttribute('aria-selected', on ? 'true' : 'false');
        li.classList.toggle('active', on);
        if (on && li.scrollIntoView) li.scrollIntoView({block: 'nearest'});
      });
      if (index >= 0) input.setAttribute('aria-activedescendant', `${idBase}-${index}`);
      else input.removeAttribute('aria-activedescendant');
    }
    function close() {
      open = false;
      list.hidden = true;
      input.setAttribute('aria-expanded', 'false');
      setActive(-1);
    }
    function show(found, query) {
      rows = found;
      shownFor = query;
      list.innerHTML = rows.map((r, i) => optionHTML(r, i, query, idBase)).join('');
      status.textContent = statusText(rows.length, query);
      open = rows.length > 0;
      list.hidden = !open;
      input.setAttribute('aria-expanded', open ? 'true' : 'false');
      setActive(-1);
    }
    function pick(index) {
      const row = rows[index];
      if (!row) return;
      input.value = row.name;
      close();
      status.textContent = '';
      onPick(row.name);
    }
    async function lookup(query) {
      const my = ++seq;
      request?.abort?.();
      request = typeof AbortController !== 'undefined' ? new AbortController() : null;
      let found;
      try { found = await search(query, request?.signal); } catch (error) { if (my === seq) close(); return; }
      if (my === seq && input.value === query) show(found || [], query);
    }

    input.addEventListener('input', () => {
      clearTimer(timer);
      const query = input.value;
      if (query.trim().length < MIN_CHARS) { seq++; request?.abort?.(); rows = []; close(); status.textContent = ''; return; }
      timer = setTimer(() => lookup(query), DEBOUNCE_MS);
    });
    input.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        if (open) { event.preventDefault(); close(); }
        return;
      }
      if (event.key === 'Enter') {
        if (open && active >= 0) { event.preventDefault(); pick(active); }
        else close();   // the form submits what was typed
        return;
      }
      if (event.key === 'Tab') { close(); return; }
      if (event.key === 'ArrowDown' && !open && rows.length && shownFor === input.value) {
        event.preventDefault();
        list.hidden = false; open = true; input.setAttribute('aria-expanded', 'true');
        setActive(0);
        return;
      }
      if (!open || ((event.key === 'Home' || event.key === 'End') && active < 0)) return;
      const next = moveActive(active, rows.length, event.key);
      if (next == null) return;
      event.preventDefault();
      setActive(next);
    });
    input.addEventListener('blur', () => close());
    // Keep focus in the field while an option is pressed, so blur doesn't close the list before the click.
    list.addEventListener('mousedown', event => event.preventDefault());
    list.addEventListener('click', event => {
      const li = event.target.closest?.('[role="option"]');
      if (li) pick(+li.dataset.index);
    });
    close();
    return {close, pick, get rows() { return rows; }, get active() { return active; }, get open() { return open; }};
  }

  const api = {attach, moveActive, optionHTML, secClass, secText, highlight, statusText, MIN_CHARS, DEBOUNCE_MS};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.AC = Object.assign(root.AC || {}, {systemPicker: api});
})(typeof window !== 'undefined' ? window : globalThis);
