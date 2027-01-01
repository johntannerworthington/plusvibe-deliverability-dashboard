/* PlusVibe deliverability dashboard: the page.
   Reads one JSON document from /api/data (written by build_dashboard.py) and does all the filtering, totals and
   drawing in the browser. No libraries and nothing loaded from the internet: charts are plain SVG.

   The page is a briefing, not a wall of numbers. "Today" says what is true, what to do first and what to keep an
   eye on. Everything else (Results, Setup, Diagnosis) is the evidence, one click away. */
(() => {
'use strict';

// ---------- small helpers ----------
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const num = n => (n == null || n === '' ? '–' : Math.round(n).toLocaleString('en-US'));
const pct = (r, n, d = 2) => (n ? (100 * r / n).toFixed(d) + '%' : '–');
const per1000 = (a, n) => (n ? (1000 * a / n).toFixed(1) : '–');
const clip = (s, n) => (s.length > n ? s.slice(0, n - 1) + '…' : s);
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
// Dates are drawn only when they are dates, so nothing else can ride into the page on one.
const A_DAY = /^\d{4}-(0[1-9]|1[0-2])-\d\d/;
const day = v => { const iso = String(v ?? ''); if (!A_DAY.test(iso)) return '–'; const [, m, d] = iso.slice(0, 10).split('-').map(Number); return `${MONTHS[m - 1]} ${d}`; };
const dayYear = v => (A_DAY.test(String(v ?? '')) ? `${day(v)}, ${String(v).slice(0, 4)}` : '–');
// true when the object has this key itself. `key in object` would also say yes to 'constructor' or 'toString'.
const hasOwn = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
const utc = iso => new Date(iso.slice(0, 10) + 'T12:00:00Z');
const addDays = (iso, n) => new Date(utc(iso).getTime() + n * 864e5).toISOString().slice(0, 10);
const weekdayOf = iso => ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'][utc(iso).getUTCDay()];
const objs = t => t.rows.map(r => Object.fromEntries(t.cols.map((c, i) => [c, r[i]])));
const color = i => `var(--c${i})`;
const cap = s => s.replace(/^./, c => c.toUpperCase());
const prose = n => (n === 'Small hosts' || n === 'Other gateways' ? n.toLowerCase() : n);
// ['A', 'B', 'C', 'D', 'E'] -> 'A, B, C and 2 other systems'
function nameList(items, word = 'and', most = 3, other = 'other systems') {
  let a = [...items];
  if (a.length > most + 1) a = [...a.slice(0, most), `${a.length - most} ${other}`];
  return a.length <= 1 ? (a[0] || '') : `${a.slice(0, -1).join(', ')} ${word} ${a[a.length - 1]}`;
}
// The US holiday on this date, if any: replies dip on these days and the chart says so.
// The same days as holiday() in build_dashboard.py, which decides whether a week counts as a holiday week: change both.
function holiday(iso) {
  const d = utc(iso), m = d.getUTCMonth() + 1, dd = d.getUTCDate(), wd = d.getUTCDay();
  if (m === 11 && wd === 4 && dd >= 22 && dd <= 28) return 'Thanksgiving';
  if (m === 12 && dd === 24) return 'Christmas Eve';
  if (m === 12 && dd === 25) return 'Christmas';
  if (m === 12 && dd === 31) return 'New Year\'s Eve';
  if (m === 1 && dd === 1) return 'New Year';
  if (m === 7 && dd === 4) return 'July 4';
  if (m === 5 && wd === 1 && dd >= 25) return 'Memorial Day';
  if (m === 9 && wd === 1 && dd <= 7) return 'Labor Day';
  return '';
}

// measures carried by every row of the cube
const MEAS = ['n', 'emails', 'r', 'r1', 'pos', 'auto', 'bounce', 'block', 'inseq', 'fresh', 'fr'];
// Replies per 1,000 emails: an email under four days old is too new to judge, so those emails (fresh) and the replies to them (fr) are both left out.
const settled = a => a.emails - a.fresh;
const per1k = a => (settled(a) >= 2 * MIN_POINT ? 1000 * (a.r - a.fr) / settled(a) : null);
const zero = () => Object.fromEntries(MEAS.map(k => [k, 0]));
const sum = rows => { const a = zero(); for (const x of rows) for (const f of MEAS) a[f] += x[f] || 0; return a; };
function agg(rows, keyFn) {
  const m = new Map();
  for (const x of rows) {
    const k = keyFn(x);
    if (k == null) continue;
    let a = m.get(k);
    if (!a) m.set(k, a = zero());
    for (const f of MEAS) a[f] += x[f] || 0;
  }
  return m;
}

const AGES = ['Under 1 week', '1 to 2 weeks', '2 to 3 weeks', '3 to 4 weeks', '4 weeks or more', 'Unknown'];
const LISTINGS = ['Not listed', 'On SURBL only', 'On Spamhaus', 'Not checked'];
const CSTATUS = { ACTIVE: 'Running', PAUSED: 'Paused', COMPLETED: 'Finished', DRAFT: 'Draft' };
const SENDERS = { Google: 'Google mailboxes', Microsoft: 'Microsoft mailboxes', Other: 'Other mailboxes', unknown: 'Mailboxes since deleted' };
const GATEWAYS = ['Proofpoint', 'Mimecast', 'Barracuda', 'Cisco', 'Other gateways'];
// A colour belongs to a mail system and never changes, so a filter cannot repaint a line. Systems past the seventh share the eighth.
const SYS_COLOR = { Google: 1, 'Microsoft 365': 2, 'Small hosts': 3, Proofpoint: 4, Mimecast: 5, Barracuda: 6, 'Other gateways': 7 };
const REST = 'Everything else';
const HOST_COLOR = { Google: 1, Microsoft: 2, Other: 3, unknown: 7 };
// who sends to whom: the first cut to make when replies move
const PAIRS = ['Google to Google', 'Google to Microsoft 365', 'Microsoft to Google', 'Microsoft to Microsoft 365', REST];
const pairOf = x => ((x.sender === 'Google' || x.sender === 'Microsoft') && (x.front === 'Google' || x.front === 'Microsoft 365') ? `${x.sender} to ${x.front}` : REST);
const BLOCKED = new Set(['Sending mailbox restricted by Microsoft', 'Security gateway or company policy', 'Sending domain blocklisted or poor reputation', 'Rejected as spam']);
const MIN_POINT = 100;  // a week needs this many contacts to get a point on a trend line
const MIN_BAR = 200;    // a group needs this many contacts to get a rate
const MIN_SENT = 200;   // a sender needs this many emails in a period to get a rate
const MIN_WEEK = 100;   // and this many in a week to get a point on its line
const SPANS = [7, 14, 30, 90];

const ICON = (() => {
  const s = body => `<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">${body}</svg>`;
  return {
    act: s('<circle cx="8" cy="8" r="8" fill="var(--critical)"/><rect x="3.6" y="7" width="8.8" height="2" rx="1" fill="#fff"/>'),
    watch: s('<path d="M8 1.6 15 14.2H1z" fill="var(--warning)" stroke="var(--warning)" stroke-width="1.4" stroke-linejoin="round"/><rect x="7.1" y="5.6" width="1.8" height="4.4" rx=".9" fill="#16181b"/><circle cx="8" cy="12" r="1.05" fill="#16181b"/>'),
    good: s('<circle cx="8" cy="8" r="8" fill="var(--good)"/><path d="M4.4 8.3l2.4 2.4 4.8-5" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'),
    ask: s('<circle cx="8" cy="8" r="7" fill="none" stroke="var(--ink3)" stroke-width="1.6" stroke-dasharray="2.6 2"/>'),
  };
})();
const stateTag = (icon, label) => `<span class="state">${ICON[icon]}${esc(label)}</span>`;
// what build_dashboard.py decided for each receiving system (judge_systems)
const VERDICT = { through: ['good', 'Getting through'], unanswered: ['watch', 'Arriving, few replies'], weak: ['watch', 'Weak'], filtered: ['act', 'Not getting through'], few: ['ask', 'Too few to judge'] };
// and for each sender against the other senders in the same campaigns (judge_senders)
const SSTATUS = { falling: ['act', 'Falling'], behind: ['act', 'Behind'], unclear: ['ask', 'Unclear'], ok: ['good', 'In line'], few: ['ask', 'Too little sending'], alone: ['ask', 'No one to compare with'], none: ['ask', 'No campaign email'] };
const SRANK = { falling: 0, behind: 1, unclear: 2, ok: 3, few: 4, alone: 5, none: 6 };

// ---------- data ----------
let P, T, cube, days, campaigns, campById, unsent, domains, mailboxes, bounces, weeks, cutoffWeek, verdict, multi, hostsSeen, S;

function prepare(payload) {
  P = payload;
  multi = P.workspaces.length > 1;
  cube = objs(P.cube);
  days = objs(P.days);
  campaigns = objs(P.campaigns);
  campById = new Map(campaigns.map(c => [c.id, c]));
  unsent = objs(P.unsent);
  domains = objs(P.domains).map(d => ({ ...d, listing: d.spamhaus === 1 ? 'On Spamhaus' : d.surbl === 1 ? 'On SURBL only' : d.spamhaus === 0 && d.surbl === 0 ? 'Not listed' : 'Not checked' }));
  mailboxes = objs(P.mailboxes);
  bounces = objs(P.bounces);
  weeks = [...new Set(cube.map(x => x.week).filter(Boolean))].sort();
  verdict = new Map(P.systems.map(s => [s.name, s.verdict]));
  hostsSeen = new Set([...cube.map(x => x.sender), ...mailboxes.map(m => m.host)]);
  // the numbers build_dashboard.py judged with (THROUGH, FILTERED, FRESH_DAYS), so the page cannot disagree with it
  T = { through: 0.6, filtered: 1 / 3, fresh_days: 4, ...(P.meta.rules || {}) };
  // a week's replies to the first email are complete once the week ended at least that many days ago
  cutoffWeek = new Date(new Date(P.meta.generated_at).getTime() - (7 + T.fresh_days) * 864e5).toISOString().slice(0, 10);
  S = prepareSenders();
}

// PlusVibe's own daily counts for every mailbox, added up three ways: by mailbox, by sending domain and by PlusVibe tag.
function prepareSenders() {
  if (!P.senders || !P.senders.mailboxes.rows.length) return null;
  const boxes = objs(P.senders.mailboxes);
  for (const b of boxes) b.weeks = new Map();
  for (const [m, w, s, r, a, b] of P.senders.weekly.rows) boxes[m].weeks.set(w, { s, r, a, b });
  const judged = new Map(objs(P.judged).map(j => [`${j.level}\u0001${j.workspace}\u0001${j.unit}`, j]));
  const domBy = new Map(domains.map(d => [d.workspace + '\u0001' + d.domain, d]));
  const four = () => ({ s: 0, r: 0, a: 0, b: 0 });
  const add = (t, v) => { t.s += v.s; t.r += v.r; t.a += v.a; t.b += v.b; };
  const cache = {};
  function units(level) {
    if (cache[level]) return cache[level];
    const m = new Map();
    for (const b of boxes) {
      const names = level === 'mailbox' ? [b.email] : level === 'domain' ? [b.domain] : (b.tags.length ? b.tags : ['No tag']);
      for (const name of names) {
        const k = b.workspace + '\u0001' + name;
        let u = m.get(k);
        if (!u) m.set(k, u = { key: k, level, workspace: b.workspace, unit: name, hosts: new Set(), tags: new Set(), doms: new Set(), boxes: 0, down: 0, added: '', span: Object.fromEntries(SPANS.map(d => [d, four()])), weeks: new Map() });
        u.boxes++;
        u.hosts.add(b.host);
        u.doms.add(b.domain);
        for (const t of b.tags) u.tags.add(t);
        if (b.status !== 'ACTIVE') u.down++;
        if (b.added && (!u.added || b.added < u.added)) u.added = b.added;
        for (const d of SPANS) add(u.span[d], { s: b['s' + d], r: b['r' + d], a: b['a' + d], b: b['b' + d] });
        for (const [w, v] of b.weeks) { let t = u.weeks.get(w); if (!t) u.weeks.set(w, t = four()); add(t, v); }
      }
    }
    return cache[level] = [...m.values()].map(u => {
      const ds = [...u.doms].map(d => domBy.get(u.workspace + '\u0001' + d)).filter(Boolean);
      const j = judged.get(`${level}\u0001${u.workspace}\u0001${u.unit}`) || null;
      return { ...u, host: u.hosts.size === 1 ? [...u.hosts][0] : 'Mixed', tagList: [...u.tags].sort(), j, status: j ? j.status : 'none',
        checked: ds.filter(d => d.spamhaus != null || d.surbl != null).length, spamhaus: ds.filter(d => d.spamhaus === 1).length, surbl: ds.filter(d => d.surbl === 1 && d.spamhaus !== 1).length };
    });
  }
  // every mailbox together, week by week: the line each sender is drawn against
  function everyone(keep) {
    const out = new Map();
    for (const b of boxes) if (keep(b)) for (const [w, v] of b.weeks) { let t = out.get(w); if (!t) out.set(w, t = four()); add(t, v); }
    return out;
  }
  return { units, everyone, weeks: P.senders.weeks, asOf: P.senders.as_of, tags: [...new Set(boxes.flatMap(b => b.tags))].sort() };
}

// Where a contact's mail lands decides everything, so every view sorts contacts the same way: behind Google, behind another
// system that lets mail through, behind one where it arrives and few reply, behind one that does not let it in, or not yet judged.
const isG = x => x.front === 'Google';
const isF = x => verdict.get(x.front) === 'filtered';
const klass = x => (isG(x) ? 'g' : isF(x) ? 'f' : verdict.get(x.front) === 'through' ? 't' : verdict.get(x.front) === 'unanswered' ? 'u' : 'o');
const namesWith = v => P.systems.filter(s => s.verdict === v && s.n).sort((a, b) => b.n - a.n).map(s => s.name);
function filteredName(short) {
  const f = namesWith('filtered');
  if (f.includes('Microsoft 365') && f.filter(s => GATEWAYS.includes(s)).length >= 3) return short ? 'Microsoft 365 and gateways' : 'Microsoft 365 and the security gateways';
  return nameList(f.map(prose)) || 'systems that are not letting mail through';
}
function classes() {
  const t = namesWith('through').filter(s => s !== 'Google'), u = namesWith('unanswered');
  return [
    { key: 'g', name: 'Google', color: color(1) },
    { key: 't', name: t.length === 1 ? t[0] : 'Other systems getting through', color: color(3) },
    { key: 'u', name: u.length === 1 ? `${u[0]}: arriving, few replies` : 'Arriving, few replies', color: color(4) },
    { key: 'f', name: namesWith('filtered').length ? cap(filteredName(true)) : 'Not getting through', color: color(2) },
    { key: 'o', name: 'Weak or too few to judge', color: color(7) },
  ];
}
// The rules judge recent sending only when there is older sending too (build_dashboard.py, WINDOW_WEEKS). The lead of the page follows them.
const inWindow = x => !P.meta.window_from || (!!x.week && x.week >= P.meta.window_from);

// ---------- state, kept in the address bar so a view can be bookmarked ----------
const DEFAULTS = { tab: 'today', sub: '', from: '', to: '', workspace: [], campaign: [], cstatus: [], sender: [], front: [], listing: [], age: [], tag: [], sstatus: [],
  by: 'week', metric: 'per1k', split: 'cls', level: 'domain', span: '14', pick: '' };
const state = JSON.parse(JSON.stringify(DEFAULTS));
const typed = {};  // what is typed in each search box, kept while the page redraws
// Anyone can put anything after the # of a link. Lists are cut to a sane length, the two weeks must be weeks the
// data holds, and every other value is checked where it is used (hasOwn(), or a comparison with the names the page knows).
function readHash() {
  const p = new URLSearchParams(location.hash.slice(1, 20000));
  for (const k in DEFAULTS) {
    const v = p.get(k);
    state[k] = Array.isArray(DEFAULTS[k]) ? (v ? v.split('|').slice(0, 500) : []) : (v ?? DEFAULTS[k]);
  }
  if (!weeks.includes(state.from)) state.from = '';
  if (!weeks.includes(state.to)) state.to = '';
  if (state.from && state.to && state.from > state.to) state.to = state.from;
  if (!hasOwn(VIEWS, state.tab)) state.tab = DEFAULTS.tab;
  // a filter keeps only values that exist in the data, so a link cannot make the page show a name of its own
  const known = { workspace: P.workspaces, campaign: campaigns.map(c => c.id), cstatus: Object.keys(CSTATUS), sender: Object.keys(SENDERS),
    front: P.systems.map(x => x.name), listing: LISTINGS, age: AGES, tag: S ? S.tags : [], sstatus: Object.keys(SSTATUS) };
  for (const k in known) { const ok = new Set(known[k]); state[k] = state[k].filter(v => ok.has(v)); }
}
function writeHash(push) {
  const p = new URLSearchParams();
  for (const k in DEFAULTS) {
    const v = state[k];
    if (Array.isArray(v) ? v.length : v !== DEFAULTS[k]) p.set(k, Array.isArray(v) ? v.join('|') : v);
  }
  const h = p.toString(), url = location.pathname + location.search + (h ? '#' + h : '');
  if (push) history.pushState(null, '', url); else history.replaceState(null, '', url);
}
function go(change) { Object.assign(state, change); writeHash(true); render(); scrollTo(0, 0); }

// does a cube row pass the filters? `skip` lists filters to ignore
function pass(x, skip = []) {
  if (!skip.includes('week')) {
    if (state.from && (!x.week || x.week < state.from)) return false;
    if (state.to && (!x.week || x.week > state.to)) return false;
  }
  for (const k of ['workspace', 'sender', 'front', 'listing', 'age']) {
    if (!skip.includes(k) && state[k].length && !state[k].includes(x[k])) return false;
  }
  if (state.campaign.length && !state.campaign.includes(x.campaign_id)) return false;
  if (state.cstatus.length && !state.cstatus.includes((campById.get(x.campaign_id) || {}).status)) return false;
  return true;
}
const passWs = x => !state.workspace.length || state.workspace.includes(x.workspace);
const passUnsent = u => passWs(u) && (!state.campaign.length || state.campaign.includes(u.campaign_id))
  && (!state.cstatus.length || state.cstatus.includes((campById.get(u.campaign_id) || {}).status))
  && (!state.front.length || state.front.includes(u.front));
const passDomain = d => passWs(d) && (!state.sender.length || state.sender.includes(d.host)) && (!state.listing.length || state.listing.includes(d.listing));
const passMailbox = m => passWs(m) && (!state.sender.length || state.sender.includes(m.host));
const running = u => (campById.get(u.campaign_id) || {}).status === 'ACTIVE';
const queued = u => running(u) && !u.paused;  // waiting to be emailed: in a running campaign and not paused one by one
const wsCol = () => (multi ? [{ k: 'workspace', label: 'Workspace' }] : []);

// ---------- filters: a short row, with the rarely used ones folded under "More" ----------
const DIMS = {
  workspace: { label: 'Workspace', options: () => P.workspaces.map(c => ({ value: c, label: c })) },
  campaign: { label: 'Campaign', options: () => {
    const out = [];
    for (const c of P.workspaces) {
      if (state.workspace.length && !state.workspace.includes(c)) continue;
      const list = campaigns.filter(x => x.workspace === c && x.leads > 10);
      if (list.length) out.push(...(multi ? [{ group: c }] : []), ...list.map(x => ({ value: x.id, label: x.name })));
    }
    return out;
  } },
  front: { label: 'Received by', options: () => P.systems.filter(s => s.n).map(s => ({ value: s.name, label: s.name === 'Unknown' ? 'Unknown or no mail server' : s.name })) },
  cstatus: { label: 'Campaign status', options: () => Object.entries(CSTATUS).map(([value, label]) => ({ value, label })) },
  sender: { label: 'Sent from', options: () => Object.entries(SENDERS).filter(([k]) => hostsSeen.has(k)).map(([value, label]) => ({ value, label })) },
  listing: { label: 'Blocklist status of the sending domain', options: () => LISTINGS.map(v => ({ value: v, label: v })) },
  age: { label: 'Mailbox age at first email', options: () => AGES.map(v => ({ value: v, label: v })) },
  tag: { label: 'PlusVibe tag', options: () => (S ? S.tags : []).map(v => ({ value: v, label: v })) },
  sstatus: { label: 'Against the others', options: () => Object.entries(SSTATUS).map(([value, v]) => ({ value, label: v[1] })) },
};
let openKey = null;
function filterBar(main, more = [], period = true) {
  main = main.filter(k => (k !== 'workspace' || multi) && DIMS[k].options().length);
  const wk = (id, val, first) => `<select id="${id}"><option value="">${first}</option>${weeks.map(w => `<option value="${w}"${w === val ? ' selected' : ''}>week of ${day(w)}</option>`).join('')}</select>`;
  const box = (k, v, checked, label) => `<label><input type="checkbox" data-dim="${k}" value="${esc(v)}"${checked ? ' checked' : ''}><span>${esc(label)}</span></label>`;
  const items = k => DIMS[k].options().map(o => (o.group ? `<div class="grp">${esc(o.group)}</div>` : box(k, o.value, state[k].includes(o.value), o.label))).join('');
  const foot = '<div class="foot"><button class="link small" data-clear type="button">Clear</button><button class="link small" data-done type="button">Done</button></div>';
  const drop = (k, label, value, on, menu) => `<details class="ms${on ? ' on' : ''}" data-k="${k}"${openKey === k ? ' open' : ''}><summary><span class="ms-l">${esc(label)}</span><span class="ms-v">${esc(value)}</span></summary><div class="menu">${menu}${foot}</div></details>`;
  let h = '';
  if (period) {
    const v = state.from && state.to ? (state.from === state.to ? `week of ${day(state.from)}` : `${day(state.from)} to ${day(state.to)}`) : state.from ? `from ${day(state.from)}` : state.to ? `to ${day(state.to)}` : 'Any week';
    h += drop('period', 'First emailed', v, state.from || state.to, `<div class="row"><span class="muted">From</span>${wk('f-from', state.from, 'the start')}</div><div class="row"><span class="muted">To</span>${wk('f-to', state.to, 'now')}</div>`);
  }
  for (const k of main) {
    const sel = state[k], one = DIMS[k].options().find(o => o.value === sel[0]) || {};
    h += drop(k, DIMS[k].label, !sel.length ? 'All' : sel.length === 1 ? (one.label || sel[0]) : `${sel.length} chosen`, sel.length, items(k));
  }
  if (more.length) {
    const n = more.reduce((a, k) => a + state[k].length, 0);
    h += drop('more', 'More filters', n ? `${n} on` : '', n, more.map(k => `<div class="grp">${esc(DIMS[k].label)}</div>${items(k)}`).join(''));
  }
  const keys = [...main, ...more];
  if (keys.some(k => state[k].length) || (period && (state.from || state.to))) h += '<button class="link small" id="reset" type="button">Clear filters</button>';
  return { html: `<div class="fbar" id="fbar">${h}</div>`, keys, period, more };
}
function wireFilters(bar) {
  const el = $('#fbar');
  if (!el) return;
  el.addEventListener('change', e => {
    const t = e.target;
    if (t.id === 'f-from' || t.id === 'f-to') {
      state[t.id === 'f-from' ? 'from' : 'to'] = t.value;
      if (state.from && state.to && state.from > state.to) state[t.id === 'f-from' ? 'to' : 'from'] = t.value;
      openKey = 'period';
    } else if (t.type === 'checkbox') {
      const k = t.dataset.dim;
      state[k] = t.checked ? [...state[k], t.value] : state[k].filter(v => v !== t.value);
      if (k === 'workspace') state.campaign = state.campaign.filter(id => !state.workspace.length || state.workspace.includes((campById.get(id) || {}).workspace));
      openKey = t.closest('.ms').dataset.k;
    }
    writeHash(); render();
  });
  el.addEventListener('click', e => {
    const t = e.target, ms = t.closest('.ms');
    if (t.id === 'reset') { for (const k of bar.keys) state[k] = []; if (bar.period) state.from = state.to = ''; openKey = null; writeHash(); render(); }
    else if (t.hasAttribute('data-clear')) {
      const k = ms.dataset.k;
      if (k === 'period') state.from = state.to = ''; else for (const d of (k === 'more' ? bar.more : [k])) state[d] = [];
      openKey = k; writeHash(); render();
    } else if (t.hasAttribute('data-done')) { openKey = null; ms.open = false; }
  });
  el.addEventListener('toggle', e => {
    const d = e.target;
    if (!d.classList || !d.classList.contains('ms')) return;
    if (d.open) { openKey = d.dataset.k; for (const o of el.querySelectorAll('.ms[open]')) if (o !== d) o.open = false; }
    else if (openKey === d.dataset.k) openKey = null;
  }, true);
}
document.addEventListener('click', e => { for (const d of document.querySelectorAll('.ms[open]')) if (!d.contains(e.target)) d.open = false; });

// ---------- tooltips ----------
const tip = $('#tip');
let cross = null;
function hideTip() { tip.hidden = true; if (cross) { cross.setAttribute('visibility', 'hidden'); cross = null; } }
document.addEventListener('mousemove', e => {
  const t = e.target.closest ? e.target.closest('[data-tip]') : null;
  if (!t) { hideTip(); return; }
  tip.innerHTML = t.dataset.tip;
  tip.hidden = false;
  const r = tip.getBoundingClientRect();
  let x = e.clientX + 14, y = e.clientY + 14;
  if (x + r.width > innerWidth - 8) x = e.clientX - r.width - 14;
  if (y + r.height > innerHeight - 8) y = e.clientY - r.height - 14;
  tip.style.left = Math.max(8, x) + 'px';
  tip.style.top = Math.max(8, y) + 'px';
  const line = t.dataset.cx && t.ownerSVGElement ? t.ownerSVGElement.querySelector('.cross') : null;
  if (cross && cross !== line) cross.setAttribute('visibility', 'hidden');
  cross = line;
  if (line) { line.setAttribute('x1', t.dataset.cx); line.setAttribute('x2', t.dataset.cx); line.setAttribute('visibility', 'visible'); }
});
document.addEventListener('scroll', hideTip, true);
const tipRow = (c, name, value) => `<div class="r"><span>${c ? `<i style="background:${c}"></i>` : ''}${esc(name)}</span><span>${value}</span></div>`;

// ---------- charts ----------
function ticks(max, count = 4) {
  if (!(max > 0)) return [0, 1];
  const raw = max / count, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw - 1e-12);
  const out = [];
  for (let v = 0; v < max + step - 1e-9; v += step) out.push(+v.toPrecision(10));
  return out;
}
const compact = v => (v >= 1e6 ? +(v / 1e6).toFixed(1) + 'M' : v >= 1000 ? +(v / 1000).toFixed(1) + 'k' : String(+v.toFixed(1)));
const legend = (series, extra = '') => `<div class="legend">${series.map(s => `<span><i${s.ref ? ' class="dash"' : ` style="background:${s.color}"`}></i>${esc(s.name)}</span>`).join('')}${extra}</div>`;
const nothing = (el, text = 'Nothing to show for these filters.') => { el.innerHTML = `<p class="empty">${esc(text)}</p>`; };

// Horizontal bars, one group per row. rows: [{label, vals: [{v, tip} | {note} | null]}], series: [{name, color}]
function hbars(el, { rows, series, fmt, label }) {
  if (!rows.length) return nothing(el);
  const W = Math.max(el.clientWidth, 280), vw = 62;
  const lw = Math.round(Math.min(W * 0.42, 18 + 7.4 * Math.max(...rows.map(r => r.label.length))));
  const bh = series.length > 1 ? 14 : 18, gap = 2, pad = 14, gh = series.length * bh + (series.length - 1) * gap;
  const H = rows.length * (gh + pad) - pad + 8;
  const max = Math.max(...rows.flatMap(r => r.vals.map(v => (v && v.v) || 0))) || 1;
  const sx = v => Math.max((W - lw - vw) * v / max, 2);
  let s = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(label)}"><line class="axis" x1="${lw}" x2="${lw}" y1="0" y2="${H}"/>`;
  rows.forEach((r, i) => {
    const y0 = 4 + i * (gh + pad);
    s += `<text class="lbl" x="${lw - 10}" y="${y0 + gh / 2}" text-anchor="end" dominant-baseline="central">${esc(clip(r.label, Math.floor(lw / 7.4)))}</text>`;
    r.vals.forEach((v, j) => {
      const y = y0 + j * (bh + gap);
      if (!v || v.v == null) { s += `<text class="none" x="${lw + 8}" y="${y + bh / 2}" dominant-baseline="central">${esc((v && v.note) || 'too few sends')}</text>`; return; }
      const w = sx(v.v), rr = Math.min(3, w / 2);
      s += `<path class="mark" fill="${series[j].color}" data-tip="${esc(v.tip)}" d="M${lw},${y}h${w - rr}a${rr},${rr} 0 0 1 ${rr},${rr}v${bh - 2 * rr}a${rr},${rr} 0 0 1 ${-rr},${rr}h${-(w - rr)}z"/>`
        + `<text class="val" x="${lw + w + 6}" y="${y + bh / 2}" dominant-baseline="central">${fmt(v.v)}</text>`;
    });
  });
  el.innerHTML = s + '</svg>';
}

// shared geometry so a line chart and the column chart under it line up
function frame(el, n, height, directLabels) {
  const W = Math.max(el.clientWidth, 300);
  const m = { l: 50, r: directLabels && W > 620 ? 190 : 16, t: 16, b: 28 };
  const iw = W - m.l - m.r, ih = height - m.t - m.b;
  return { W, m, iw, ih, height, X: i => m.l + iw * (i + 0.5) / n, band: iw / n, direct: directLabels && W > 620 };
}
function axes(f, tk, fmt, xs, xfmt, tickAt) {
  const top = tk[tk.length - 1], Y = v => f.m.t + f.ih - f.ih * v / top;
  let s = '';
  for (const t of tk) s += `<line class="gridline" x1="${f.m.l}" x2="${f.m.l + f.iw}" y1="${Y(t)}" y2="${Y(t)}"/><text x="${f.m.l - 10}" y="${Y(t)}" text-anchor="end" dominant-baseline="central">${fmt(t)}</text>`;
  const marks = xs.map((x, i) => i).filter(i => (tickAt ? tickAt(xs[i]) : true));
  const step = Math.ceil(marks.length / Math.max(1, Math.floor(f.iw / 62)));
  marks.forEach((i, j) => { if (j % step === 0) s += `<text x="${f.X(i)}" y="${f.height - 8}" text-anchor="middle">${esc(xfmt(xs[i]))}</text>`; });
  return { s, Y };
}
// name each series at its right-hand end, nudged apart so labels never overlap
function endLabels(f, ends) {
  ends.sort((a, b) => a.y - b.y);
  for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 16) ends[i].y = ends[i - 1].y + 16;
  return ends.map(e => `<text class="lbl" x="${f.m.l + f.iw + 14}" y="${e.y}" dominant-baseline="central">${esc(clip(e.name, 27))}</text>`).join('');
}

// Lines over time. series: [{name, color, ref, pts: Map(x -> {v, sub, hollow})}]. A series marked ref is drawn dashed, as the thing to compare with.
function lines(el, { xs, xfmt, series, fmt, axisFmt, label, height = 300, empty }) {
  const all = series.flatMap(sr => xs.map(x => sr.pts.get(x)).filter(Boolean));
  if (!all.length) return nothing(el, empty);
  const f = frame(el, xs.length, height, series.length <= 4);
  const tk = ticks(Math.max(...all.map(p => p.v)) || 1), { s: ax, Y } = axes(f, tk, axisFmt || fmt, xs, xfmt);
  let s = `<svg width="${f.W}" height="${height}" viewBox="0 0 ${f.W} ${height}" role="img" aria-label="${esc(label)}">${ax}<line class="cross" x1="0" x2="0" y1="${f.m.t}" y2="${f.m.t + f.ih}" visibility="hidden"/>`;
  const ends = [];
  for (const sr of series) {
    let d = '', pen = false, last = null;
    xs.forEach((x, i) => {
      const p = sr.pts.get(x);
      if (!p) { pen = false; return; }
      d += `${pen ? 'L' : 'M'}${f.X(i).toFixed(1)},${Y(p.v).toFixed(1)}`;
      pen = true; last = p;
    });
    s += `<path class="line${sr.ref ? ' ref' : ''}" stroke="${sr.color}" d="${d}"/>`;
    xs.forEach((x, i) => {
      const p = sr.pts.get(x);
      if (p) s += `<circle class="dot" cx="${f.X(i).toFixed(1)}" cy="${Y(p.v).toFixed(1)}" r="${sr.ref ? 3 : p.hollow ? 4 : 5}" fill="${p.hollow ? 'var(--paper)' : sr.color}"${p.hollow ? ` style="stroke:${sr.color}"` : ''}/>`;
    });
    if (last) ends.push({ name: sr.name, y: Y(last.v) });
  }
  if (f.direct) s += endLabels(f, ends);
  xs.forEach((x, i) => {
    const rows = series.map(sr => { const p = sr.pts.get(x); return p ? tipRow(sr.color, sr.name, `<b>${fmt(p.v)}</b>${p.sub ? ' · ' + esc(p.sub) : ''}${p.hollow ? ' · not final' : ''}`) : ''; }).join('');
    if (rows) s += `<rect class="hit" x="${f.X(i) - f.band / 2}" y="${f.m.t}" width="${f.band}" height="${f.ih}" data-cx="${f.X(i).toFixed(1)}" data-tip="${esc(`<b>${esc(xfmt(x, true))}</b>${rows}`)}"/>`;
  });
  el.innerHTML = s + '</svg>';
}

// Stacked columns over time; hovering a column lists every part. series: [{name, color, vals: Map(x -> number)}], notes: x -> text
function columns(el, { xs, xfmt, series, label, unit, height = 220, tickAt, notes, reserve = false }) {
  const totals = xs.map(x => series.reduce((a, sr) => a + (sr.vals.get(x) || 0), 0));
  if (!Math.max(0, ...totals)) return nothing(el);
  const f = frame(el, xs.length, height, reserve);  // reserve keeps the right-hand margin of the line chart above, so the two line up
  const tk = ticks(Math.max(...totals)), { s: ax, Y } = axes(f, tk, compact, xs, xfmt, tickAt), top = tk[tk.length - 1];
  const bw = Math.min(xs.length <= 12 ? 44 : 26, Math.max(3, f.band - 2));  // a 2px gap of paper between neighbours
  let s = `<svg width="${f.W}" height="${height}" viewBox="0 0 ${f.W} ${height}" role="img" aria-label="${esc(label)}">${ax}`;
  xs.forEach((x, i) => {
    const present = series.filter(sr => sr.vals.get(x) > 0), x0 = f.X(i) - bw / 2;
    let y = f.m.t + f.ih;
    present.forEach((sr, j) => {
      const v = sr.vals.get(x), h = f.ih * v / top, isTop = j === present.length - 1;
      y -= h;
      const hh = Math.max(h - (j ? 2 : 0), 1), rr = isTop ? Math.min(3, bw / 2, hh) : 0;  // 2px gap between stacked parts
      s += `<path class="mark" fill="${sr.color}" d="M${x0},${y + hh}v${-(hh - rr)}a${rr},${rr} 0 0 1 ${rr},${-rr}h${bw - 2 * rr}a${rr},${rr} 0 0 1 ${rr},${rr}v${hh - rr}z"/>`;
    });
    const note = notes ? notes(x) : '';
    if (note) {
      // the name of a holiday sits clear of the taller columns beside it, with a leader down to its own day
      const span = Math.ceil(note.length * 3.4 / f.band), near = totals.slice(Math.max(0, i - span), i + span + 1);
      const ny = Math.max(10, Y(Math.max(...near)) - 12), end = Y(totals[i]) - 4;
      s += `<text class="mark-note" x="${f.X(i)}" y="${ny}" text-anchor="middle">${esc(note)}</text>` + (end - ny > 8 ? `<line class="leader" x1="${f.X(i)}" x2="${f.X(i)}" y1="${ny + 5}" y2="${end}"/>` : '');
    }
    const rows = series.map(sr => (sr.vals.get(x) ? tipRow(sr.color, sr.name, `<b>${num(sr.vals.get(x))}</b>`) : '')).join('');
    s += `<rect class="hit" x="${f.X(i) - f.band / 2}" y="${f.m.t}" width="${f.band}" height="${f.ih}" data-tip="${esc(`<b>${esc(xfmt(x, true))}</b>${note ? ' · ' + esc(note) : ''}${rows}${series.length > 1 || !rows ? tipRow('', 'All ' + unit, `<b>${num(totals[i])}</b>`) : ''}`)}"/>`;
  });
  el.innerHTML = s + '</svg>';
}

// A line small enough for a table cell: one value per week, gaps where there was too little sending, a dot on the newest.
function spark(vals, max, label) {
  if (vals.filter(v => v != null).length < 2) return '<span class="of">–</span>';
  const W = 92, H = 24, n = vals.length, X = i => 4 + (W - 8) * i / (n - 1), Y = v => H - 4 - (H - 8) * Math.min(v, max) / max;
  let d = '', pen = false, last = null;
  vals.forEach((v, i) => {
    if (v == null) { pen = false; return; }
    d += `${pen ? 'L' : 'M'}${X(i).toFixed(1)},${Y(v).toFixed(1)}`;
    pen = true; last = [X(i), Y(v)];
  });
  return `<svg class="spark" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(label)}"><line x1="0" x2="${W}" y1="${H - 3.5}" y2="${H - 3.5}"/><path d="${d}"/><circle cx="${last[0].toFixed(1)}" cy="${last[1].toFixed(1)}" r="2.2"/></svg>`;
}

// ---------- tables ----------
const sorts = {};
function dataTable(el, { id, cols, rows, sort, limit = 0, empty = 'Nothing to show for these filters.', onRow, isOn }) {
  const st = sorts[id] || (sorts[id] = { k: sort[0], dir: sort[1], all: false });
  const draw = () => {
    if (!rows.length) { el.innerHTML = `<p class="empty">${esc(empty)}</p>`; return; }
    const col = cols.find(c => c.k === st.k) || cols[0], val = col.sort || (r => r[col.k]);
    const blank = v => v == null || v === '';
    const sorted = [...rows].sort((a, b) => {
      const x = val(a), y = val(b);
      if (blank(x) || blank(y)) return blank(x) - blank(y);  // blanks always last
      return (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y))) * st.dir;
    });
    const shown = limit && !st.all ? sorted.slice(0, limit) : sorted;
    el.innerHTML = `<div class="scroll"><table><thead><tr>${cols.map(c => `<th class="${c.num ? 'num' : ''}${c.wrap ? ' wrapok' : ''}" data-k="${c.k}"${c.title ? ` title="${esc(c.title)}"` : ''}>${esc(c.label)}<span class="arrow">${st.k === c.k ? (st.dir > 0 ? '↑' : '↓') : ''}</span></th>`).join('')}</tr></thead>`
      + `<tbody>${shown.map((r, i) => `<tr${onRow ? ` class="click${isOn && isOn(r) ? ' on' : ''}" data-i="${i}"` : ''}>${cols.map(c => `<td class="${c.num ? 'num' : ''}${c.long ? ' long' : ''}">${c.fmt ? c.fmt(r) : esc(r[c.k] ?? '')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`
      + (shown.length < sorted.length ? `<p style="margin-top:10px"><button class="link small" data-all type="button">Show all ${num(sorted.length)} rows</button></p>` : '');
    el._rows = shown;
  };
  el.onclick = e => {
    const th = e.target.closest('th[data-k]'), tr = e.target.closest('tr[data-i]');
    if (th) {
      const k = th.dataset.k;
      if (st.k === k) st.dir = -st.dir; else { st.k = k; st.dir = cols.find(c => c.k === k).num ? -1 : 1; }
      draw();
    } else if (e.target.closest('[data-all]')) { st.all = true; draw(); }
    else if (tr && onRow) onRow(el._rows[+tr.dataset.i]);
  };
  draw();
}
// a small fixed table (flag breakdowns, evidence)
function miniTable(t) {
  const numeric = t.cols.map((_, i) => t.rows.every(r => typeof r[i] === 'number' || /^-?[\d,.]+%?$/.test(String(r[i]))));
  const cell = v => (typeof v === 'number' ? (Number.isInteger(v) ? num(v) : String(v)) : esc(v ?? ''));
  return `<div class="scroll"><table class="mini"><thead><tr>${t.cols.map((c, i) => `<th class="wrapok${numeric[i] ? ' num' : ''}">${esc(c)}</th>`).join('')}</tr></thead><tbody>${t.rows.map(r => `<tr>${r.map((v, i) => `<td class="${numeric[i] ? 'num' : ''}">${cell(v)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}
const more = (label, html) => `<details class="more"><summary>${esc(label)}</summary>${html}</details>`;
const rate = (a, d = 2) => pct(a.r, a.n, d);
const rateSort = a => (a.n ? a.r / a.n : null);
const rateOf = a => (a.n >= MIN_BAR ? `${rate(a)} <span class="of">of ${num(a.n)}</span>` : a.n ? `<span class="of">only ${num(a.n)} contacts</span>` : '–');
const pctAxis = v => +(100 * v).toFixed(2) + '%';
const sec = (title, note, body) => `<section class="sec"><div class="sec-head"><h2>${esc(title)}</h2>${note ? `<span class="note">${note}</span>` : ''}</div>${body}</section>`;
// a search box that keeps what was typed while the page redraws
const search = (id, placeholder) => `<input type="search" id="${id}" value="${esc(typed[id] || '')}" placeholder="${esc(placeholder)}" aria-label="${esc(placeholder)}">`;
const typedIn = id => { const el = $('#' + id); typed[id] = el ? el.value : ''; return typed[id].trim().toLowerCase(); };

// ---------- the parts of the briefing ----------
const mine = f => !state.workspace.length || !f.workspaces.length || f.workspaces.some(c => state.workspace.includes(c));
function flagBody(f) {
  let own = '';
  if (state.workspace.length === 1 && f.breakdown && f.breakdown.cols[0] === 'Workspace') {
    const rows = f.breakdown.rows.filter(r => r[0] === state.workspace[0]);
    if (rows.length === 1) own = `<p class="muted">${esc(state.workspace[0])}: ${f.breakdown.cols.slice(1).map((c, i) => `${esc(c.toLowerCase())} ${typeof rows[0][i + 1] === 'number' ? num(rows[0][i + 1]) : esc(rows[0][i + 1])}`).join(', ')}.</p>`;
  }
  return `<div class="body"><p>${esc(f.detail)}</p>${own}<p class="do">${esc(f.action)}</p>${f.breakdown ? miniTable(f.breakdown) : ''}</div>`;
}
function flagMeta(f) {
  const active = new Set(cube.map(x => x.workspace)).size;
  const since = f.is_new ? '<span class="new">New</span>' : f.first_seen > P.meta.tracking_since ? `<span>since ${day(f.first_seen)}</span>` : '';
  const who = multi && f.workspaces.length && f.workspaces.length < active && !state.workspace.length ? `<span>${f.workspaces.length > 3 ? `${f.workspaces.length} of ${active} workspaces` : esc(nameList(f.workspaces))}</span>` : '';
  return since + who;
}
const todoItem = f => `<li><div><h3 class="t-title">${esc(f.title)}</h3><p class="t-why">${esc(f.why)}</p>${flagMeta(f) ? `<div class="t-meta">${flagMeta(f)}</div>` : ''}${more('The detail, and exactly what to do', flagBody(f))}</div></li>`;
const watchItem = f => `<details class="watch"><summary><span class="w-title">${esc(f.title)}</span><span class="w-why">${esc(f.why)}</span><span class="w-since">${f.is_new ? 'New' : f.first_seen > P.meta.tracking_since ? 'since ' + day(f.first_seen) : ''}</span></summary>${flagBody(f)}</details>`;

// One row per receiving system: how much mail goes there, what comes back, what is waiting to go.
function systemsTable(rows, waiting) {
  const all = sum(rows).n || 1, order = { through: 0, unanswered: 1, weak: 2, filtered: 3, few: 4 };
  const list = P.systems.map(s => ({ s, a: sum(rows.filter(x => x.front === s.name)), q: waiting.get(s.name) || 0 })).filter(r => r.a.n || r.q)
    .sort((x, y) => order[x.s.verdict] - order[y.s.verdict] || y.a.n - x.a.n);
  if (!list.length) return '<p class="empty">Nothing sent yet.</p>';
  const top = Math.max(0.0001, ...list.filter(r => r.a.n >= MIN_BAR).map(r => r.a.r / r.a.n));
  const bar = (main, side, w, cls) => `<div class="barcell"><div class="v"><span>${main}</span><span class="of">${side}</span></div><div class="track"><div class="fill ${cls}" style="width:${Math.max(0, Math.min(100, w)).toFixed(1)}%"></div></div></div>`;
  let last = null;
  return `<div class="scroll"><table><thead><tr><th>Received by</th><th>Verdict</th><th>Contacts emailed</th><th>Replied</th><th class="num wrapok" title="Out-of-office and other automatic replies. Only mail that was delivered to a mailbox gets one.">Automatic replies per 1,000</th><th class="num wrapok" title="Bounces that cite spam, policy, reputation or a blocklist">Refused outright</th><th class="num wrapok" title="Leads in running campaigns that have not been emailed yet and are not paused">Queued to send</th></tr></thead><tbody>`
    + list.map(({ s, a, q }) => {
      const split = last !== null && last !== s.verdict; last = s.verdict;
      return `<tr${split ? ' class="split"' : ''}><td>${esc(s.name === 'Unknown' ? 'Unknown or no mail server' : s.name)}</td><td>${stateTag(...VERDICT[s.verdict])}</td>`
        + `<td>${bar(num(a.n), pct(a.n, all, 0), 100 * a.n / all, '')}</td>`
        + `<td>${a.n >= MIN_BAR ? bar(rate(a), `${num(a.r)} ${a.r === 1 ? 'reply' : 'replies'}`, 100 * (a.r / a.n) / top, 'rate') : `<span class="of">${a.n ? 'too few to say' : '–'}</span>`}</td>`
        + `<td class="num">${a.n >= MIN_BAR ? per1000(a.auto, a.n) : '–'}</td><td class="num">${a.n >= MIN_BAR ? pct(a.block, a.n, 1) : '–'}</td><td class="num">${q ? num(q) : '–'}</td></tr>`;
    }).join('') + '</tbody></table></div>';
}
const queuedBySystem = keep => { const m = new Map(); for (const u of unsent) if (keep(u) && queued(u)) m.set(u.front, (m.get(u.front) || 0) + u.n); return m; };
const RULE = 'With 500 or more contacts on both sides: replies at 60% or more of Google\'s rate is "getting through". Under that, automatic replies decide. If they keep pace with Google\'s (60% or more) the mail is "arriving, few replies". If not, it is "not getting through" when replies are under a third of Google\'s, and "weak" in between.';
const sourceNote = () => (P.meta.looked_up
  ? "What stands in front of the recipient decides whether mail arrives. Read from each recipient domain's public mail-server record, not from PlusVibe's label."
  : 'Step 2 (check_domains.py) has not run yet, so this goes by PlusVibe\'s own labels, which miss some security gateways.')
  + (P.meta.window_from ? ` Counted on contacts first emailed since ${day(P.meta.window_from)}, so old results do not hide a change; Results shows every week.` : '');

// Human replies by the day they arrived, stacked by where the contact's mail lands.
function dayChart(el, rows, { from, to, key, series, unit = 'replies', field = 'r', height }) {
  const xs = [];
  for (let d = from; d <= to; d = addDays(d, 1)) xs.push(d);
  const cell = new Map();
  for (const x of rows) { const k = key(x); if (k != null && x.day >= from && x.day <= to) cell.set(k + '\u0001' + x.day, (cell.get(k + '\u0001' + x.day) || 0) + x[field]); }
  const shown = series.map(sr => ({ ...sr, vals: new Map(xs.map(d => [d, cell.get(sr.key + '\u0001' + d) || 0])) })).filter(sr => [...sr.vals.values()].some(Boolean));
  columns(el, { xs, series: shown, unit, height, label: `Human ${unit} by the day they arrived`, notes: holiday,
    xfmt: (d, long) => (long ? `${weekdayOf(d)}, ${day(d)}` : day(d)), tickAt: d => utc(d).getUTCDay() === 1 });
  return { xs, shown };
}
const dayTable = ({ xs, shown }) => miniTable({ cols: ['Day', ...shown.map(s => s.name), 'All'],
  rows: xs.map(d => [`${weekdayOf(d).slice(0, 3)} ${day(d)}${holiday(d) ? ' (' + holiday(d) + ')' : ''}`, ...shown.map(s => s.vals.get(d) || 0), shown.reduce((a, s) => a + (s.vals.get(d) || 0), 0)]) });
const lastDay = () => days.reduce((m, x) => (x.day > m ? x.day : m), P.meta.pulled_at.slice(0, 10));
const zone = () => `this computer's time zone${P.meta.time_zone ? ` (${P.meta.time_zone})` : ''}`;

// ---------- views ----------
const VIEWS = {
  today(el) {
    const rows = cube.filter(x => passWs(x) && inWindow(x)), g = sum(rows.filter(isG)), f = sum(rows.filter(isF));
    const filtered = namesWith('filtered'), through = namesWith('through'), quiet = namesWith('unanswered');
    const flags = P.flags.filter(mine), act = flags.filter(x => x.severity === 'act' && x.role !== 'headline'), watch = flags.filter(x => x.severity !== 'act');
    const one = state.workspace.length === 1 ? state.workspace[0] : '';

    // the lead: what is true today, said once
    let head, stand;
    if (!cube.length) {
      head = 'Nothing has been sent yet.';
      stand = 'PlusVibe shows no campaign email sent from this workspace. Run it again once a campaign has been sending for a few days.';
    } else if (filtered.length) {
      head = `Mail is reaching ${nameList(through.map(prose))}. It is not reaching ${nameList(filtered.map(prose), 'or')}.`;
      stand = `<b>${rate(g)}</b> of contacts behind Google have replied. Behind ${filtered.length > 1 ? 'the systems that are not letting it through' : esc(prose(filtered[0]))} it is <b>${rate(f)}</b>.`;
    } else {
      head = through.length ? 'Mail is getting through everywhere there is enough sending to judge.' : 'There is not enough sending yet to judge where mail gets through.';
      stand = g.n ? `<b>${rate(g)}</b> of contacts behind Google have replied.` : '';
      if (!through.length) stand += ' A system is judged once it and Google each have 500 contacts emailed.';
    }
    if (cube.length && quiet.length) stand += ` Behind ${esc(nameList(quiet.map(prose)))} the mail arrives, but few people reply.`;
    const when = new Date(P.meta.generated_at);
    const scope = !multi ? '' : state.workspace.length ? `<span class="scope">${esc(nameList(state.workspace, 'and', 3, 'other workspaces'))} only<button type="button" id="allws" aria-label="Show all workspaces">×</button></span>` : `<span>All ${num(P.workspaces.length)} workspaces</span>`;

    const to = lastDay(), from = addDays(to, -34);
    const dayRows = days.filter(passWs);
    const board = !multi ? [] : P.workspaces.map(c => {
      const r = cube.filter(x => x.workspace === c && inWindow(x)), mb = mailboxes.filter(m => m.workspace === c), d = domains.filter(x => x.workspace === c);
      return { workspace: c, all: sum(r), g: sum(r.filter(isG)), f: sum(r.filter(isF)), queue: unsent.filter(u => u.workspace === c && queued(u) && isF(u)).reduce((a, u) => a + u.n, 0),
        down: mb.filter(m => m.status !== 'ACTIVE').reduce((a, m) => a + m.n, 0), boxes: mb.reduce((a, m) => a + m.n, 0),
        listed: d.filter(x => x.spamhaus === 1 || x.surbl === 1).length, doms: d.length, todo: P.flags.filter(x => x.severity === 'act' && x.role !== 'headline' && x.workspaces.includes(c)).length };
    }).filter(r => r.all.n || r.queue || r.down);
    const fname = filtered.length ? filteredName() : 'systems not getting through';

    el.innerHTML = `
      <div class="dateline"><span>${when.toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric' })}</span>${scope}</div>
      <h1 class="headline">${esc(head)}</h1>
      ${stand ? `<p class="standfirst">${stand}</p>` : ''}
      ${sec('Do first', act.length > 3 ? `The top three of ${num(act.length)}, in order.` : act.length > 1 ? 'In order.' : '',
        act.length ? `<ol class="todo">${act.slice(0, 3).map(todoItem).join('')}</ol>${act.length > 3 ? more(`${num(act.length - 3)} more that need action`, `<ol class="todo" start="4" style="counter-reset: todo 3">${act.slice(3).map(todoItem).join('')}</ol>`) : ''}`
          : `<p class="allclear">Nothing needs action${one ? ' for ' + esc(one) : ''} today.</p>`)}
      ${watch.length ? sec('Keep an eye on', 'No action needed yet. Open a line for the detail.', watch.map(watchItem).join('')) : ''}
      ${sec('Where the mail goes', sourceNote(), systemsTable(rows, queuedBySystem(passWs)))}
      ${sec('Replies by the day they arrived', `Replies a person wrote over the last five weeks, in ${esc(zone())}. Replies dip on a holiday and part of them arrive in the days after.`,
        '<div id="td-legend"></div><div class="chart" id="td-days"></div><div id="td-daytable"></div>')}
      ${multi ? sec('Workspaces', 'Choose a workspace to see this page for that workspace alone.', '<div id="td-board"></div>') : ''}
      ${P.cleared.length ? `<p class="foot-note">Cleared in the last 7 days: ${P.cleared.map(c => `${esc(c.title)} (${day(c.resolved_on)})`).join('; ')}.</p>` : ''}`;
    const drawn = dayChart($('#td-days'), dayRows, { from, to, key: klass, series: classes() });
    $('#td-legend').innerHTML = drawn.shown.length > 1 ? legend(drawn.shown) : '';
    $('#td-daytable').innerHTML = drawn.shown.length ? more('Show as a table', dayTable(drawn)) : '';
    if (multi) dataTable($('#td-board'), { id: 'board', sort: ['n', -1], rows: board, onRow: r => go({ workspace: one === r.workspace ? [] : [r.workspace] }), cols: [
      { k: 'workspace', label: 'Workspace', fmt: r => (state.workspace.includes(r.workspace) ? `<b>${esc(r.workspace)}</b>` : esc(r.workspace)) },
      { k: 'n', label: 'Contacts emailed', num: true, sort: r => r.all.n, fmt: r => num(r.all.n) },
      { k: 'g', label: 'Replies from Google', num: true, wrap: true, sort: r => rateSort(r.g), fmt: r => rateOf(r.g) },
      { k: 'f', label: `Replies from ${fname}`, num: true, wrap: true, sort: r => rateSort(r.f), fmt: r => rateOf(r.f) },
      { k: 'queue', label: 'Queued for those systems', num: true, wrap: true, fmt: r => (r.queue ? num(r.queue) : '–') },
      { k: 'down', label: 'Broken mailboxes', num: true, wrap: true, fmt: r => (r.down ? `${num(r.down)} <span class="of">of ${num(r.boxes)}</span>` : '–') },
      { k: 'listed', label: 'Domains on a blocklist', num: true, wrap: true, fmt: r => (r.listed ? `${num(r.listed)} <span class="of">of ${num(r.doms)}</span>` : '–') },
      { k: 'todo', label: 'To do', num: true, fmt: r => (r.todo ? num(r.todo) : '–') },
    ] });
    const back = $('#allws');
    if (back) back.onclick = () => go({ workspace: [] });
  },

  results(el) {
    const subs = [['time', 'Over time'], ['senders', 'By sender'], ...(multi ? [['workspaces', 'By workspace']] : []), ['campaigns', 'By campaign'], ['bounces', 'Bounces']];
    const sub = subs.some(([k]) => k === state.sub) ? state.sub : 'time';
    const bar = sub === 'senders' ? filterBar(['workspace', 'sender', 'tag', 'sstatus'], [], false) : filterBar(['workspace', 'campaign', 'front'], ['cstatus', 'sender', 'listing', 'age']);
    el.innerHTML = subNav('results', subs, sub) + bar.html + '<div id="pane"></div>';
    wireFilters(bar);
    RESULTS[sub]($('#pane'));
  },

  setup(el) {
    const sub = state.sub === 'mailboxes' ? 'mailboxes' : 'domains';
    const bar = filterBar(sub === 'domains' ? ['workspace', 'sender', 'listing'] : ['workspace', 'sender'], [], false);
    el.innerHTML = subNav('setup', [['domains', 'Sending domains'], ['mailboxes', 'Mailboxes']], sub) + bar.html + '<div id="pane"></div>';
    wireFilters(bar);
    SETUP[sub]($('#pane'));
  },

  // Why mail is not getting through: the finding, the one lead, what is ruled out, what to test next.
  diagnosis(el) {
    const filtered = namesWith('filtered'), D = P.diagnosis, by = v => D.filter(d => v.includes(d.verdict));
    const judgedAny = P.systems.some(s => s.name !== 'Google' && s.verdict !== 'few');
    const cause = (d, quiet) => `<article class="cause${quiet ? ' quiet' : ''}"><h3>${esc(d.cause)}</h3><p>${esc(d.evidence)}</p>${d.table ? more('The numbers', miniTable(d.table)) : ''}</article>`;
    const group = (title, note, list, quiet) => (list.length ? sec(title, note, list.map(d => cause(d, quiet)).join('')) : '');
    const labels = objs(P.labels), ms = labels.filter(l => l.label === 'Microsoft'), msN = ms.reduce((a, l) => a + l.n, 0);
    const hidden = ms.filter(l => GATEWAYS.includes(l.front)).reduce((a, l) => a + l.n, 0);
    const gate = P.meta.looked_up && msN && hidden ? `Of the contacts PlusVibe labels Microsoft, <b>${pct(hidden, msN, 0)}</b> sit behind a security gateway that makes its own decision. ` : '';
    el.innerHTML = `
      <h1 class="pagehead">${filtered.length ? `Why mail is not reaching ${esc(nameList(filtered.map(prose), 'or'))}` : judgedAny ? 'No receiving system is shutting your mail out' : 'Not enough sending yet to diagnose anything'}</h1>
      <p class="standfirst">${filtered.length ? `${gate}This page tests each possible cause against your own sending, every time you run it. It can rule causes out. It cannot see inside a spam filter, so the last step is always a test inbox.`
        : judgedAny ? `Every system with enough sending to judge is letting your mail in.${D.length ? ' The tests below still ran on your sending.' : ''}` : 'A system is judged once it and Google each have 500 contacts emailed. Until then there is nothing to diagnose.'}</p>
      ${sec('The systems', RULE + (P.meta.window_from ? ` Counted on contacts first emailed since ${day(P.meta.window_from)}.` : ''), systemsTable(cube.filter(inWindow), queuedBySystem(() => true)))}
      ${group('The best lead', 'A place in your own data where it worked.', by(['lead']))}
      ${group('What the data points to', '', by(['supported', 'contributes']))}
      ${group('Not tested yet', 'The data here cannot settle these.', by(['untested']))}
      ${group('No effect seen', 'Tested, and it made no difference.', by(['no_effect']), true)}
      ${group('Ruled out', '', by(['ruled_out']), true)}`;
  },
};

const subNav = (tab, items, cur) => `<nav class="sub" aria-label="Views">${items.map(([k, l]) => `<a href="#tab=${tab}&sub=${k}" data-sub="${k}"${k === cur ? ' aria-current="page"' : ''}>${l}</a>`).join('')}</nav>`;

const RESULTS = {
  time(el) {
    const C = classes(), sysName = n => (SYS_COLOR[n] ? n : REST);
    // the seven campaigns with the most contacts under the filters get a line each
    const topCamps = [...agg(cube.filter(x => pass(x)), x => x.campaign_id).entries()].sort((a, b) => b[1].n - a[1].n).slice(0, 7).map(([id]) => id);
    const SPLITS = {
      cls: { label: 'Getting through or not', key: klass, order: C.map(c => c.key), name: k => C.find(c => c.key === k).name, color: k => C.find(c => c.key === k).color, drop: ['o'] },
      pair: { label: 'Sending pair (who sends to whom)', key: pairOf, order: PAIRS, color: (n, i) => color([1, 2, 3, 4, 7][i]) },
      front: { label: 'Received by', key: x => sysName(x.front), order: [...Object.keys(SYS_COLOR), REST], color: n => color(SYS_COLOR[n] || 8) },
      sender: { label: 'Sent from', key: x => x.sender, order: Object.keys(SENDERS), name: k => SENDERS[k], color: n => color(HOST_COLOR[n]) },
      campaign: { label: 'Campaign', key: x => (topCamps.includes(x.campaign_id) ? x.campaign_id : 'other'), order: [...topCamps, 'other'], name: k => (k === 'other' ? 'Other campaigns' : (campById.get(k) || {}).name || k), color: (n, i) => color(i + 1) },
      ...(multi ? { workspace: { label: 'Workspace', key: x => (P.workspaces.indexOf(x.workspace) < 7 ? x.workspace : 'Other workspaces'), order: [...P.workspaces.slice(0, 7), 'Other workspaces'], color: (n, i) => color(i + 1) } } : {}),
      listing: { label: 'Blocklist status of the sending domain', key: x => x.listing, order: LISTINGS, color: (n, i) => color(i + 1), weekOnly: true },
      age: { label: 'Mailbox age at first email', key: x => x.age, order: AGES, color: (n, i) => color(i + 1), weekOnly: true },
      none: { label: 'No split', key: () => 'all', order: ['all'], name: () => 'All contacts', color: () => color(1) },
    };
    const byDay = state.by === 'day';
    let sk = hasOwn(SPLITS, state.split) ? state.split : 'cls';
    if (byDay && SPLITS[sk].weekOnly) sk = 'cls';
    const SP = SPLITS[sk], nm = k => (SP.name ? SP.name(k) : k);
    const pick = (id, cur, opts) => `<select id="${id}">${Object.entries(opts).map(([k, o]) => `<option value="${k}"${k === cur ? ' selected' : ''}>${esc(o.label)}</option>`).join('')}</select>`;
    const seg = `<div class="seg" role="group" aria-label="Count by"><button type="button" data-by="week" aria-pressed="${!byDay}">Week first emailed</button><button type="button" data-by="day" aria-pressed="${byDay}">Day replies arrived</button></div>`;
    const wire = () => {
      for (const b of el.querySelectorAll('[data-by]')) b.onclick = () => { state.by = b.dataset.by; state.metric = DEFAULTS.metric; writeHash(); render(); };  // the two ways of counting have different measures
      const m = $('#t-metric'), s = $('#t-split');
      if (m) m.onchange = e => { state.metric = e.target.value; writeHash(); render(); };
      if (s) s.onchange = e => { state.split = e.target.value; writeHash(); render(); };
    };

    if (byDay) {
      const DM = { r: { label: 'Replies', unit: 'replies' }, pos: { label: 'Positive replies', unit: 'positive replies' } };
      const field = state.metric === 'pos' ? 'pos' : 'r';
      const keep = x => passWs(x) && (!state.campaign.length || state.campaign.includes(x.campaign_id)) && (!state.cstatus.length || state.cstatus.includes((campById.get(x.campaign_id) || {}).status))
        && (!state.sender.length || state.sender.includes(x.sender)) && (!state.front.length || state.front.includes(x.front));
      const rows = days.filter(keep), to = state.to ? addDays(state.to, 6) : lastDay();
      const first = rows.reduce((m, x) => (x.day < m ? x.day : m), to), from = state.from || (first < addDays(to, -69) ? addDays(to, -69) : first);
      const series = SP.order.map((k, i) => ({ key: k, name: nm(k), color: SP.color(k, i) }));
      const skipped = ['listing', 'age'].filter(k => state[k].length).map(k => DIMS[k].label.toLowerCase());
      el.innerHTML = `<div class="tools">${seg}<label>Show ${pick('t-metric', field, DM)}</label><label>Split by ${pick('t-split', sk, Object.fromEntries(Object.entries(SPLITS).filter(([, o]) => !o.weekOnly)))}</label></div>
        <h2 class="viewhead">${esc(DM[field].label)} by the day they arrived</h2>
        <div id="tr-legend"></div><div class="chart" id="tr-days"></div>
        <p class="foot-note">Each reply a person wrote is counted on the day it came in (${esc(zone())}), whichever email it answered. Weekends and holidays show as dips, and part of what they hold back arrives on the days after.${skipped.length ? ` The filter on ${skipped.join(' and ')} does not apply to this view.` : ''}</p>
        <div id="tr-table"></div>`;
      const { xs, shown } = dayChart($('#tr-days'), rows, { from, to, key: SP.key, series, field, unit: DM[field].unit, height: 300 });
      $('#tr-legend').innerHTML = shown.length > 1 ? legend(shown) : '';
      $('#tr-table').innerHTML = shown.length ? more('Show as a table', dayTable({ xs, shown })) : '';
      wire();
      return;
    }

    const rising = 'Still rising: follow-ups are still going out';
    const METRICS = {
      per1k: { label: 'Replies per 1,000 emails sent', f: per1k, ok: a => per1k(a) != null, hollow: a => a.fresh / a.n > 0.25, open: 'Not final: some of its emails are too new to count', fmt: v => v.toFixed(1), axis: v => String(+v.toFixed(1)),
        note: 'Every reply a person wrote against every email sent, leaving out emails under four days old and the replies to them. A week that is still getting follow-ups is not marked down, and a holiday week is judged on all its emails, not just the first.' },
      reply: { label: 'Reply rate so far', f: a => a.r / a.n, hollow: a => a.inseq / a.n > 0.25, open: rising, fmt: v => (100 * v).toFixed(2) + '%', axis: pctAxis, note: 'Share of contacts who have replied to any email so far. Recent weeks are still getting follow-ups, so their points will rise.' },
      first: { label: 'Reply rate to the first email', f: a => a.r1 / a.n, hollow: (a, w) => w > cutoffWeek, open: 'Still rising: the week is too recent', fmt: v => (100 * v).toFixed(2) + '%', axis: pctAxis, note: 'Only replies that came before the second email. Quick to settle, but it overstates a holiday dip, because many people answer the follow-ups instead.' },
      positive: { label: 'Positive reply rate so far', f: a => a.pos / a.n, hollow: a => a.inseq / a.n > 0.25, open: rising, fmt: v => (100 * v).toFixed(2) + '%', axis: pctAxis, note: 'A positive reply is a reply a person wrote that has carried one of the labels PlusVibe counts as positive (Interested and the like), unless its latest label is a negative one.' },
      auto: { label: 'Automatic replies per 1,000 contacts', f: a => 1000 * a.auto / a.n, hollow: () => false, fmt: v => v.toFixed(1), axis: v => String(+v.toFixed(1)), note: 'Out-of-office and other automatic replies. Only mail that was delivered to a mailbox gets one, so this is the best sign in your own numbers that mail arrived.' },
      blocked: { label: 'Refused outright', f: a => a.block / a.n, hollow: () => false, fmt: v => (100 * v).toFixed(1) + '%', axis: pctAxis, note: 'Bounces that cite spam, policy, reputation or a blocklist. Bad addresses are not counted.' },
    };
    const mk = hasOwn(METRICS, state.metric) ? state.metric : 'per1k', M = METRICS[mk];
    const rows = cube.filter(x => pass(x) && x.week);
    const xs = [...new Set(rows.map(x => x.week))].sort();
    const cell = agg(rows, x => { const k = SP.key(x); return k == null ? null : k + '\u0001' + x.week; });
    const keys = SP.order.filter(k => !(SP.drop || []).includes(k) && xs.some(w => cell.has(k + '\u0001' + w)));
    const good = a => a && a.n >= MIN_POINT && (!M.ok || M.ok(a));
    const series = keys.map(k => ({ name: nm(k), color: SP.color(k, SP.order.indexOf(k)),
      pts: new Map(xs.map(w => [w, cell.get(k + '\u0001' + w)]).filter(([, a]) => good(a)).map(([w, a]) => [w, { v: M.f(a), sub: `${num(a.n)} contacts`, hollow: M.hollow(a, w) }])),
      vals: new Map(xs.map(w => [w, (cell.get(k + '\u0001' + w) || {}).n || 0])), cells: new Map(xs.map(w => [w, cell.get(k + '\u0001' + w)])) }));
    const xfmt = (w, long) => (long ? `First emailed in the week of ${day(w)}` : day(w));
    const fe = P.meta.first_email_dates || {}, anyHollow = series.some(sr => [...sr.pts.values()].some(p => p.hollow));
    el.innerHTML = `<div class="tools">${seg}<label>Show ${pick('t-metric', mk, METRICS)}</label><label>Split by ${pick('t-split', sk, SPLITS)}</label></div>
      <h2 class="viewhead">${esc(M.label)}, by the week a contact was first emailed</h2>
      ${series.length > 1 || anyHollow ? legend(series.length > 1 ? series : [], anyHollow ? `<span><i class="hollow"></i>${esc(M.open)}</span>` : '') : ''}
      <div class="chart" id="tr-line"></div>
      <p class="foot-note">${esc(M.note)} Each contact is counted once, in the week of their first email. A week needs ${MIN_POINT} contacts to get a point.${sk === 'cls' ? ' Systems that are weak or too few to judge are left out of this split.' : ''}${fe.total && fe.exact < fe.total ? ` PlusVibe keeps only the date of a contact's latest email, so the first-email date is exact for ${pct(fe.exact, fe.total, 0)} of contacts and worked out for the rest from the order the leads were loaded (usually within a day or two). From now on each new contact's date is fixed on the first run that sees it.` : ''}</p>
      ${more('Show as a table', miniTable({ cols: ['First emailed', ...series.flatMap(sr => [sr.name, 'Contacts'])], rows: xs.map(w => [`week of ${day(w)}`, ...series.flatMap(sr => { const a = sr.cells.get(w); return [good(a) ? M.fmt(M.f(a)) : '–', a ? a.n : 0]; })]) }))}
      ${sec('Contacts first emailed each week', 'How much sending sits behind each point above.', `${series.length > 1 ? legend(series) : ''}<div class="chart" id="tr-vol"></div>`)}`;
    lines($('#tr-line'), { xs, xfmt, series, fmt: M.fmt, axisFmt: M.axis, label: `${M.label} by week of first email, split by ${SP.label}` });
    columns($('#tr-vol'), { xs, xfmt, series, unit: 'contacts', label: 'Contacts first emailed each week', height: 200, reserve: series.length <= 4 });
    wire();
  },

  // Each sender over time, in PlusVibe's own counts: total replies, the ones a person wrote and the automatic ones.
  // Both kinds falling together points at spam. Only people's replies falling points at the offer, the list or the campaign.
  senders(el) {
    if (!S) return nothing(el, 'PlusVibe gave no daily counts for the mailboxes on the last run, so there is nothing to show here yet.');
    const LEVELS = { tag: ['Tag', 'tags'], domain: ['Sending domain', 'sending domains'], mailbox: ['Mailbox', 'mailboxes'] };
    const level = hasOwn(LEVELS, state.level) ? state.level : 'domain', span = SPANS.includes(+state.span) ? +state.span : 14;
    const W = S.weeks, wi = W.map((_, i) => i), lastWeek = W.length - 1;
    const tot = v => v.r + v.a, per = (k, v) => (v && v.s >= MIN_SENT ? 1000 * k / v.s : null), one = v => (v == null ? '–' : v.toFixed(1));
    const before = u => (span < 90 ? { s: u.span[90].s - u.span[span].s, r: u.span[90].r - u.span[span].r, a: u.span[90].a - u.span[span].a } : null);
    const change = u => { const now = per(tot(u.span[span]), u.span[span]), was = before(u) && per(tot(before(u)), before(u)); return now != null && was ? now / was - 1 : null; };
    const list = S.units(level).filter(u => passWs(u) && (!state.sender.length || [...u.hosts].some(h => state.sender.includes(h)))
      && (!state.tag.length || (level === 'tag' ? state.tag.includes(u.unit) : u.tagList.some(t => state.tag.includes(t)))) && (!state.sstatus.length || state.sstatus.includes(u.status)));
    const picked = state.pick ? S.units(level).find(u => u.key === state.pick) : null;
    const weekly = (u, f) => wi.map(i => { const v = u.weeks.get(i); return v && v.s >= MIN_WEEK ? 1000 * f(v) / v.s : null; });
    const sent = list.reduce((a, u) => a + u.span[span].s, 0), everyRate = (() => { const a = list.reduce((t, u) => { t.s += u.span[90].s; t.k += tot(u.span[90]); return t; }, { s: 0, k: 0 }); return a.s ? 1000 * a.k / a.s : 0; })();
    const sparkMax = Math.max(1, 3 * everyRate);
    const counts = Object.keys(SSTATUS).map(k => [k, list.filter(u => u.status === k).length]).filter(([k, n]) => n && k !== 'none');
    const levelSeg = `<div class="seg" role="group" aria-label="Group by">${Object.entries(LEVELS).map(([k, v]) => `<button type="button" data-level="${k}" aria-pressed="${k === level}">${v[0]}</button>`).join('')}</div>`;
    const spanSeg = `<div class="seg" role="group" aria-label="Period">${SPANS.map(d => `<button type="button" data-span="${d}" aria-pressed="${d === span}">${d} days</button>`).join('')}</div>`;
    const xfmt = (i, long) => (long ? `Week of ${day(W[i])}${i === lastWeek ? ', so far' : ''}` : day(W[i]));

    // the sender that was chosen from the table: what the comparison says, then its own line week by week
    let focus = '';
    if (picked) {
      const j = picked.j, now = picked.span[span];
      const split = !j ? '' : j.human === 'low' && j.auto === 'low' ? ' Replies people wrote and automatic replies are both low, which points at spam.'
        : j.human === 'low' && j.auto === 'ok' ? ' Automatic replies keep pace, so its mail is arriving. What is low is people answering.'
        : j.human === 'ok' && j.auto === 'low' ? ' Replies people wrote keep pace. Only the automatic replies are low.' : '';
      const says = !j ? 'It has not emailed a campaign contact that is on record, so there is nothing to compare.'
        : j.status === 'alone' ? 'No other sender emailed the same campaigns in the same weeks, so there is nothing to compare it with. Read its own line, week by week.'
        : j.status === 'falling' ? `Falling. On contacts first emailed in the last three weeks it got ${num(j.ro)} replies where the other senders in the same campaigns predict ${j.rx}. Before that it kept pace: ${num(j.eo)} against ${j.ex}.`
        : j.status === 'behind' ? `Behind. It got ${num(j.o)} replies, people's and automatic together, where the other senders in the same campaigns predict ${j.x}.`
        : j.status === 'ok' ? `In line with the other senders in the same campaigns: ${num(j.o)} replies against ${j.x} predicted.`
        : j.status === 'unclear' ? `Under the other senders in the same campaigns, but not by more than luck explains: ${num(j.o)} replies against ${j.x} predicted.`
        : `Too little sending to judge. The other senders predict ${j.x} replies for it so far, and it takes 5.`;
      focus = `<div class="focus" id="focus"><h3>${esc(picked.unit)}</h3><p class="reading">${esc(says + (j && (j.status === 'falling' || j.status === 'behind') ? split : ''))}</p>
        <div class="facts"><span>${esc(picked.host === 'Mixed' ? 'Google and Microsoft mailboxes' : SENDERS[picked.host] || picked.host)}</span>${level !== 'mailbox' ? `<span>${num(picked.boxes)} ${picked.boxes === 1 ? 'mailbox' : 'mailboxes'}${picked.down ? `, ${num(picked.down)} not connected` : ''}</span>` : ''}
          <span>${num(now.s)} emails in the last ${span} days</span>${picked.added ? `<span>added ${dayYear(picked.added)}</span>` : ''}${picked.tagList.length && level !== 'tag' ? `<span>tagged ${esc(picked.tagList.join(', '))}</span>` : ''}
          <button class="link" id="unpick" type="button">Close</button></div>
        <div id="fo-legend"></div><div class="chart" id="fo-chart"></div><div id="fo-table"></div></div>`;
    }
    el.innerHTML = `<div class="tools">${levelSeg}${spanSeg}${search('se-q', `Find a ${LEVELS[level][0].toLowerCase()}`)}</div>
      ${focus || (level === 'tag' ? '<h2 class="viewhead">Total replies per 1,000 emails, week by week, for each tag</h2><div id="tg-legend"></div><div class="chart" id="tg-chart"></div>' : '')}
      <p class="foot-note" style="margin:0 0 14px">${num(list.length)} ${LEVELS[level][1]}, ${num(sent)} emails in the last ${span} days${counts.length ? `: ${counts.map(([k, n]) => `${num(n)} ${SSTATUS[k][1].toLowerCase()}`).join(', ')}` : ''}. ${picked ? '' : 'Choose a row to see that sender week by week.'}</p>
      <div id="se-table"></div>
      <p class="foot-note">These are PlusVibe's own counts for each mailbox and day, up to ${dayYear(S.asOf)}: campaign emails sent, replies a person wrote, automatic replies (out of office and the like) and bounces. Total is the two kinds of reply together. A rate needs ${MIN_SENT} emails in the period and a point on a line needs ${MIN_WEEK} in the week. The newest days are never final, because replies to the latest emails are still coming in.${level === 'tag' ? ' A mailbox with two tags is counted under both.' : ''}</p>
      <p class="foot-note">"Against the others" compares each sender with the other senders in the same campaign, the same week of first emails and the same receiving system, email for email (first emails with first emails, follow-ups with follow-ups), so the copy, the list and the calendar are the same on both sides. It takes for granted that a campaign's leads were spread across its mailboxes. If you changed the mailboxes on a campaign part-way through a week, the old and the new ones emailed different parts of your list, and a gap between them may be the list. A sender is judged once the others predict 5 replies for it, which a single mailbox at 15 emails a day rarely reaches in a month: read sending domains and tags first. How to read a fall: both kinds of reply down together points at spam, unless the campaigns have just moved on to their follow-ups, which get fewer replies of both kinds (these graphs count every email); only replies people wrote down points at the offer, the list or the campaign.</p>`;

    const head = `, last ${span} days`;
    const cols = [
      ...wsCol(),
      { k: 'unit', label: LEVELS[level][0], long: level !== 'domain' },
      { k: 'host', label: 'Host' },
      ...(level !== 'mailbox' ? [{ k: 'boxes', label: 'Mailboxes', num: true, fmt: u => num(u.boxes) + (u.down ? ` <span class="of">${num(u.down)} down</span>` : '') }] : []),
      { k: 'status', label: 'Against the others', wrap: true, title: 'Replies seen against the replies the other senders in the same campaign, week and receiving system predict', sort: u => SRANK[u.status] * 1e9 - Math.min(u.span[span].s, 1e9 - 1),
        fmt: u => (u.status === 'none' ? '<span class="of">–</span>' : stateTag(...SSTATUS[u.status])) + (u.j && u.j.x >= 5 ? ` <span class="of">${num(u.j.o)} of ${u.j.x} expected</span>` : '') },
      { k: 's', label: 'Emails sent' + head, num: true, wrap: true, sort: u => u.span[span].s, fmt: u => num(u.span[span].s) },
      { k: 't', label: 'Replies per 1,000 emails: total', num: true, wrap: true, sort: u => per(tot(u.span[span]), u.span[span]), fmt: u => (u.span[span].s >= MIN_SENT ? `<b>${one(per(tot(u.span[span]), u.span[span]))}</b>` : u.span[span].s ? `<span class="of">only ${num(u.span[span].s)} emails</span>` : '–') },
      { k: 'r', label: 'People\'s', num: true, wrap: true, title: 'Replies a person wrote, per 1,000 emails', sort: u => per(u.span[span].r, u.span[span]), fmt: u => one(per(u.span[span].r, u.span[span])) },
      { k: 'a', label: 'Automatic', num: true, wrap: true, title: 'Out-of-office and other automatic replies, per 1,000 emails', sort: u => per(u.span[span].a, u.span[span]), fmt: u => one(per(u.span[span].a, u.span[span])) },
      ...(span < 90 ? [
        { k: 'was', label: 'Total before that', num: true, wrap: true, title: `Total replies per 1,000 emails in the days before the last ${span}, as far back as PlusVibe keeps daily counts (90 days)`, sort: u => per(tot(before(u)), before(u)), fmt: u => one(per(tot(before(u)), before(u))) },
        { k: 'chg', label: 'Change', num: true, title: `Total replies per 1,000 emails in the last ${span} days against the days before them`, sort: change, fmt: u => { const c = change(u); return c == null ? '–' : `${c > 0 ? '+' : c < 0 ? '−' : ''}${Math.abs(100 * c).toFixed(0)}%`; } },
      ] : []),
      { k: 'wk', label: 'Total, week by week', wrap: true, sort: u => u.span[span].s, fmt: u => spark(weekly(u, tot), sparkMax, 'Total replies per 1,000 emails by week') },
      { k: 'b', label: 'Bounces per 1,000', num: true, wrap: true, sort: u => per(u.span[span].b, u.span[span]), fmt: u => one(per(u.span[span].b, u.span[span])) },
      { k: 'bl', label: 'On a blocklist', wrap: true, sort: u => (u.checked ? -(2 * u.spamhaus + u.surbl) : null),
        fmt: u => (!u.checked ? '<span class="of">Not checked</span>' : level === 'tag' ? (u.spamhaus + u.surbl ? `${num(u.spamhaus + u.surbl)} <span class="of">of ${num(u.checked)} domains</span>` : 'No') : u.spamhaus ? stateTag('watch', 'Spamhaus') : u.surbl ? stateTag('watch', 'SURBL') : 'No') },
    ];
    const draw = () => {
      const q = typedIn('se-q');
      dataTable($('#se-table'), { id: 'senders-' + level, sort: ['status', 1], limit: 60, rows: q ? list.filter(u => (u.unit + ' ' + u.tagList.join(' ')).toLowerCase().includes(q)) : list,
        cols, onRow: u => go({ pick: state.pick === u.key ? '' : u.key }), isOn: u => u.key === state.pick,
        empty: 'No sender matches. PlusVibe keeps daily counts for 90 days, and only for mailboxes that sent campaign email.' });
    };
    $('#se-q').oninput = draw;
    draw();
    for (const b of el.querySelectorAll('[data-level]')) b.onclick = () => { Object.assign(state, { level: b.dataset.level, pick: '' }); writeHash(); render(); };
    for (const b of el.querySelectorAll('[data-span]')) b.onclick = () => { state.span = b.dataset.span; writeHash(); render(); };

    const point = (v, k) => ({ v: 1000 * k / v.s, sub: `${num(k)} from ${num(v.s)} emails` });
    const line = (name, c, weeksOf, f, ref) => ({ name, color: c, ref, pts: new Map(wi.map(i => [i, weeksOf.get(i)]).filter(([, v]) => v && v.s >= MIN_WEEK).map(([i, v]) => [i, { ...point(v, f(v)), hollow: i === lastWeek && !ref }])) });
    if (picked) {
      const everyone = S.everyone(b => b.workspace === picked.workspace);
      const series = [line('Total', color(1), picked.weeks, tot), line('Replies people wrote', color(3), picked.weeks, v => v.r), line('Automatic replies', color(4), picked.weeks, v => v.a),
        line(`All senders${multi ? ' in ' + picked.workspace : ''}, total`, 'var(--ink3)', everyone, tot, true)];
      $('#fo-legend').innerHTML = legend(series, `<span><i class="hollow"></i>This week so far</span>`);
      lines($('#fo-chart'), { xs: wi, xfmt, series, fmt: v => v.toFixed(1), axisFmt: v => String(+v.toFixed(1)), height: 280, label: `Replies per 1,000 emails by week for ${picked.unit}`,
        empty: `No week with ${MIN_WEEK} emails from this sender yet, so there is no line to draw. The counts are in the table below.` });
      $('#fo-table').innerHTML = more('Show as a table', miniTable({ cols: ['Week of', 'Emails sent', 'Replies people wrote', 'Automatic replies', 'Bounces', 'Total per 1,000 emails'],
        rows: wi.filter(i => picked.weeks.get(i)).map(i => { const v = picked.weeks.get(i); return [day(W[i]) + (i === lastWeek ? ' (so far)' : ''), v.s, v.r, v.a, v.b, v.s >= MIN_WEEK ? (1000 * tot(v) / v.s).toFixed(1) : '–']; }) }));
      $('#unpick').onclick = () => go({ pick: '' });
    } else if (level === 'tag') {
      const top = [...list].sort((a, b) => b.span[90].s - a.span[90].s).slice(0, 7);
      const series = top.map((u, i) => line(u.unit, color(i + 1), u.weeks, tot));
      $('#tg-legend').innerHTML = series.length > 1 ? legend(series) : '';
      lines($('#tg-chart'), { xs: wi, xfmt, series, fmt: v => v.toFixed(1), axisFmt: v => String(+v.toFixed(1)), height: 280, label: 'Total replies per 1,000 emails by week, one line per tag',
        empty: S.tags.length ? `No tag has a week with ${MIN_WEEK} emails yet.` : 'No mailbox has a tag in PlusVibe. Tag your mailboxes by supplier or by batch there, and each group gets its own line here.' });
    }
  },

  workspaces(el) {
    const rows = cube.filter(x => pass(x)), fname = filteredName();
    const list = P.workspaces.map(c => {
      const r = rows.filter(x => x.workspace === c), d = domains.filter(x => x.workspace === c), mb = mailboxes.filter(x => x.workspace === c);
      const g = sum(r.filter(isG)), f = sum(r.filter(isF));
      const v = !r.length ? ['ask', 'No sends yet'] : g.n < 500 || f.n < 500 ? ['ask', 'Too few to judge'] : f.r / f.n < T.filtered * g.r / g.n ? ['act', 'Not getting through'] : f.r / f.n < T.through * g.r / g.n ? ['watch', 'Weak'] : ['good', 'Getting through'];
      return { workspace: c, all: sum(r), g, f, v, queued: unsent.filter(u => u.workspace === c && queued(u) && isF(u) && passUnsent(u)).reduce((a, u) => a + u.n, 0),
        domains: d.length, sh: d.filter(x => x.spamhaus === 1).length, su: d.filter(x => x.surbl === 1).length,
        boxes: mb.reduce((a, m) => a + m.n, 0), down: mb.filter(m => m.status !== 'ACTIVE').reduce((a, m) => a + m.n, 0) };
    }).filter(r => passWs(r) && (r.all.n || r.boxes));
    el.innerHTML = `<p class="foot-note" style="margin:0 0 14px">The verdict compares each workspace's replies from ${esc(fname)} with its own replies from Google: under a third is "not getting through", under 60% is "weak". Both need 500 contacts. Choose a workspace to see its campaigns.</p><div id="ws-table"></div>`;
    dataTable($('#ws-table'), { id: 'workspaces', sort: ['n', -1], rows: list, onRow: r => go({ workspace: [r.workspace], campaign: [], sub: 'campaigns' }), cols: [
      { k: 'workspace', label: 'Workspace' },
      { k: 'v', label: `Into ${fname}`, wrap: true, sort: r => r.v[1], fmt: r => stateTag(...r.v) },
      { k: 'n', label: 'Contacts', num: true, sort: r => r.all.n, fmt: r => num(r.all.n) },
      { k: 'g', label: 'Replies from Google', num: true, wrap: true, sort: r => rateSort(r.g), fmt: r => rateOf(r.g) },
      { k: 'f', label: 'Replies from those systems', num: true, wrap: true, sort: r => rateSort(r.f), fmt: r => rateOf(r.f) },
      { k: 'auto', label: 'Automatic replies per 1,000: Google, then those systems', num: true, wrap: true, title: 'Out-of-office and other automatic replies per 1,000 contacts. Only mail that was delivered to a mailbox gets one. Sorts by the second figure.', sort: r => (r.f.n ? r.f.auto / r.f.n : null), fmt: r => (r.all.n ? `${per1000(r.g.auto, r.g.n)} <span class="of">and</span> ${per1000(r.f.auto, r.f.n)}` : '–') },
      { k: 'block', label: 'Refused outright by those systems', num: true, wrap: true, sort: r => (r.f.n ? r.f.block / r.f.n : null), fmt: r => pct(r.f.block, r.f.n, 1) },
      { k: 'queued', label: 'Queued for those systems', num: true, wrap: true, fmt: r => (r.queued ? num(r.queued) : '–') },
      { k: 'domains', label: 'Sending domains', num: true, wrap: true, fmt: r => num(r.domains) },
      { k: 'sh', label: 'On Spamhaus', num: true, wrap: true, fmt: r => num(r.sh) },
      { k: 'su', label: 'On SURBL', num: true, wrap: true, fmt: r => num(r.su) },
      { k: 'boxes', label: 'Mailboxes', num: true, fmt: r => num(r.boxes) },
      { k: 'down', label: 'Broken', num: true, fmt: r => (r.down ? stateTag('act', num(r.down)) : '–') },
    ] });
  },

  campaigns(el) {
    const rows = cube.filter(x => pass(x)), any = namesWith('filtered').length > 0;
    const all = agg(rows, x => x.campaign_id), g = agg(rows.filter(isG), x => x.campaign_id), f = agg(rows.filter(isF), x => x.campaign_id);
    const queue = new Map(), queueF = new Map(), paused = new Map();
    const bump = (m, u) => m.set(u.campaign_id, (m.get(u.campaign_id) || 0) + u.n);
    for (const u of unsent) if (passUnsent(u)) { if (u.paused) bump(paused, u); else { bump(queue, u); if (isF(u)) bump(queueF, u); } }
    const list = campaigns.filter(c => passWs(c) && (!state.campaign.length || state.campaign.includes(c.id)) && (!state.cstatus.length || state.cstatus.includes(c.status)))
      .map(c => ({ ...c, a: all.get(c.id) || zero(), g: g.get(c.id) || zero(), f: f.get(c.id) || zero(), queue: queue.get(c.id) || 0, queueF: queueF.get(c.id) || 0, paused: paused.get(c.id) || 0 }))
      .filter(c => c.a.n || c.queue || c.paused);
    el.innerHTML = `<div class="tools">${search('ca-q', 'Find a campaign')}<span class="muted small">${num(list.length)} ${list.length === 1 ? 'campaign' : 'campaigns'} with contacts or leads waiting</span></div><div id="ca-table"></div>`;
    const draw = () => {
      const q = typedIn('ca-q');
      dataTable($('#ca-table'), { id: 'campaigns', sort: ['n', -1], limit: 60, rows: q ? list.filter(c => (c.name + ' ' + c.workspace).toLowerCase().includes(q)) : list, cols: [
        ...wsCol(),
        { k: 'name', label: 'Campaign', long: true },
        { k: 'status', label: 'Status', title: 'With PlusVibe\'s provider matching on, Google mailboxes email the leads PlusVibe labels Google, and Microsoft mailboxes the ones it labels Microsoft. "Any host" marks the campaigns where it is off.', sort: c => (CSTATUS[c.status] || c.status) + (c.matching ? '' : ' any'), fmt: c => esc(CSTATUS[c.status] || c.status) + (c.matching ? '' : ' <span class="of">any host</span>') },
        { k: 'n', label: 'Contacts', num: true, sort: c => c.a.n, fmt: c => num(c.a.n) },
        { k: 'r', label: 'Reply rate so far', num: true, wrap: true, sort: c => rateSort(c.a), fmt: c => rate(c.a) },
        { k: 'per', label: 'Replies per 1,000 emails', num: true, wrap: true, title: 'Every reply a person wrote against every email sent, leaving out emails under four days old and the replies to them. Needs 200 such emails.', sort: c => per1k(c.a), fmt: c => (per1k(c.a) == null ? (c.a.n ? '<span class="of">too new</span>' : '–') : per1k(c.a).toFixed(1)) },
        { k: 'g', label: 'From Google', num: true, wrap: true, sort: c => rateSort(c.g), fmt: c => rateOf(c.g) },
        ...(any ? [{ k: 'f', label: 'From systems not getting through', num: true, wrap: true, sort: c => rateSort(c.f), fmt: c => rateOf(c.f) }] : []),
        { k: 'pos', label: 'Positive', num: true, sort: c => c.a.pos, fmt: c => num(c.a.pos) },
        { k: 'auto', label: 'Automatic replies per 1,000', num: true, wrap: true, title: 'Out-of-office and other automatic replies per 1,000 contacts. Only mail that was delivered to a mailbox gets one.', sort: c => (c.a.n >= MIN_BAR ? c.a.auto / c.a.n : null), fmt: c => (c.a.n >= MIN_BAR ? per1000(c.a.auto, c.a.n) : '–') },
        { k: 'block', label: 'Refused outright', num: true, wrap: true, sort: c => (c.a.n ? c.a.block / c.a.n : null), fmt: c => pct(c.a.block, c.a.n, 1) },
        { k: 'queue', label: 'Leads not yet sent', num: true, wrap: true, title: 'Not emailed yet and not paused', fmt: c => (c.queue ? num(c.queue) : '–') },
        ...(any ? [{ k: 'queueF', label: 'Of those, for systems not getting through', num: true, wrap: true, fmt: c => (c.queueF ? num(c.queueF) : '–') }] : []),
        { k: 'paused', label: 'Paused before any email', num: true, wrap: true, fmt: c => (c.paused ? num(c.paused) : '–') },
        { k: 'last_sent', label: 'Last new contact', wrap: true, fmt: c => day(c.last_sent) },
      ] });
    };
    $('#ca-q').oninput = draw;
    draw();
  },

  bounces(el) {
    const skip = ['age'];
    const b = bounces.filter(x => pass(x, skip)), contacts = cube.filter(x => pass(x, skip));
    const GROUPS = [['Google', x => x.front === 'Google'], ['Microsoft 365', x => x.front === 'Microsoft 365'], ['Security gateways', x => GATEWAYS.includes(x.front)], ['Small hosts', x => x.front === 'Small hosts']];
    const n = sum(contacts).n, groupN = GROUPS.map(([, fn]) => sum(contacts.filter(fn)).n);
    const cats = new Map();
    for (const x of b) {
      const c = cats.get(x.category) || { cat: x.category, n: 0, g: GROUPS.map(() => 0) };
      c.n += x.n; GROUPS.forEach(([, fn], i) => { if (fn(x)) c.g[i] += x.n; });
      cats.set(x.category, c);
    }
    const list = [...cats.values()].sort((a, c) => c.n - a.n), total = list.reduce((a, c) => a + c.n, 0);
    const ex = c => P.bounce_examples.filter(e => e.category === c).sort((a, c2) => c2.n - a.n);
    const blocked = list.filter(c => BLOCKED.has(c.cat)).reduce((a, c) => a + c.n, 0), gone = (cats.get('Address or domain not found') || { n: 0 }).n;
    if (!total) return nothing(el, n ? 'No bounces for these filters.' : 'Nothing to show for these filters.');
    el.innerHTML = `
      <p class="standfirst" style="margin-top:0"><b>${num(total)}</b> ${total === 1 ? 'bounce' : 'bounces'}, ${pct(total, n, 1)} of ${num(n)} contacts emailed. <b>${num(blocked)}</b> ${blocked === 1 ? 'was' : 'were'} refused as spam, by policy or for reputation; <b>${num(gone)}</b> ${gone === 1 ? 'was a bad or dead address' : 'were bad or dead addresses'}.${state.age.length ? ' The mailbox age filter does not apply to bounces.' : ''}</p>
      ${sec('Why mail bounced', 'Each bounce is sorted into a reason by the wording of the rejection.', '<div class="chart" id="bo-chart"></div>')}
      ${sec('Reasons, by who received', 'Per 1,000 contacts emailed behind that system, so systems of different sizes compare fairly.', '<div id="bo-table"></div>')}
      ${sec('The wording behind each reason', 'The most common messages. Email addresses, links, IP addresses and most server names are shown as "…".', list.map(c => more(`${c.cat} (${num(c.n)})`, miniTable({ cols: ['Bounces', 'Message'], rows: ex(c.cat).map(e => [e.n, e.text]) }))).join(''))}`;
    hbars($('#bo-chart'), { label: 'Bounces by reason', series: [{ name: 'Bounces', color: color(1) }], fmt: num,
      rows: list.map(c => ({ label: c.cat, vals: [{ v: c.n, tip: `<b>${esc(c.cat)}</b>${tipRow('', 'Bounces', `<b>${num(c.n)}</b>`)}${tipRow('', 'Share of bounces', pct(c.n, total, 0))}${tipRow('', 'Per 1,000 contacts', per1000(c.n, n))}${tipRow('', 'Counts as refused', BLOCKED.has(c.cat) ? 'Yes' : 'No')}` }] })) });
    dataTable($('#bo-table'), { id: 'bounces', sort: ['n', -1], rows: list, cols: [
      { k: 'cat', label: 'Reason', long: true },
      { k: 'blocked', label: 'Counts as refused', wrap: true, sort: c => (BLOCKED.has(c.cat) ? 'Yes' : 'No'), fmt: c => (BLOCKED.has(c.cat) ? 'Yes' : 'No') },
      { k: 'n', label: 'Bounces', num: true, fmt: c => num(c.n) },
      { k: 'share', label: 'Share of bounces', num: true, wrap: true, sort: c => c.n, fmt: c => pct(c.n, total, 0) },
      ...GROUPS.map(([name], i) => ({ k: 'g' + i, label: `${name}, per 1,000`, num: true, wrap: true, sort: c => (groupN[i] ? c.g[i] / groupN[i] : null), fmt: c => per1000(c.g[i], groupN[i]) })),
    ] });
  },
};

const SETUP = {
  domains(el) {
    const rows = cube.filter(x => passWs(x) && (!state.sender.length || state.sender.includes(x.sender))), doms = domains.filter(passDomain), any = namesWith('filtered').length > 0;
    if (!doms.length) return nothing(el, domains.length ? 'No sending domain matches these filters.' : 'No mailboxes in PlusVibe yet, so there are no sending domains to show.');
    const PATHS = [{ name: 'Replies from Google', color: color(1) }, ...(any ? [{ name: `Replies from ${filteredName()}`, color: color(2) }] : [])];
    const byListing = LISTINGS.map(l => ({ l, g: sum(rows.filter(x => x.listing === l && isG(x))), f: sum(rows.filter(x => x.listing === l && isF(x))) })).filter(r => r.g.n || r.f.n);
    const bar = (a, name) => (a.n >= MIN_BAR ? { v: a.r / a.n, tip: `<b>${esc(name)}</b>${tipRow('', 'Reply rate', `<b>${rate(a)}</b>`)}${tipRow('', 'Replies', num(a.r))}${tipRow('', 'Contacts', num(a.n))}${tipRow('', 'Refused outright', pct(a.block, a.n, 1))}` } : { note: a.n ? `only ${num(a.n)} contacts` : 'none sent' });
    // share of domains listed, by day checked
    const hist = objs(P.history).filter(h => passWs(h) && (!state.sender.length || state.sender.includes(h.host)));
    const dates = [...new Set(hist.map(h => h.date))].sort();
    const share = (k, ck) => new Map(dates.map(d => { const hs = hist.filter(h => h.date === d), c = hs.reduce((a, h) => a + h[ck], 0); return [d, c ? { v: hs.reduce((a, h) => a + h[k], 0) / c, sub: `${num(hs.reduce((a, h) => a + h[k], 0))} of ${num(c)} domains` } : null]; }).filter(([, p]) => p));
    const histSeries = [{ name: 'On Spamhaus', color: color(1), pts: share('spamhaus', 'sh_checked') }, { name: 'On SURBL', color: color(2), pts: share('surbl', 'su_checked') }];
    const site = d => (d.forward == null ? '' : d.forward === 'itself' ? 'Own page' : d.forward === 'human check' ? 'Human check' : d.forward === 'no website' ? 'No website' : 'Forwards to ' + d.forward);
    const count = fn => doms.filter(fn).length, sh = count(d => d.spamhaus === 1), su = count(d => d.surbl === 1), checked = count(d => d.first_checked);
    const fw = count(d => site(d).startsWith('Forwards')), hc = count(d => d.forward === 'human check'), own = count(d => d.forward === 'itself'), none = count(d => d.forward === 'no website');
    const sites = [[fw, n => `${num(n)} ${n === 1 ? 'forwards its' : 'forward their'} website to another site`], [hc, n => `${num(n)} ${n === 1 ? 'shows' : 'show'} a human check first`], [own, n => `${num(n)} ${n === 1 ? 'shows its' : 'show their'} own page`], [none, n => `${num(n)} ${n === 1 ? 'has' : 'have'} no website`]].filter(([n]) => n).map(([n, f]) => f(n));
    el.innerHTML = `
      <p class="standfirst" style="margin-top:0"><b>${num(doms.length)}</b> sending ${doms.length === 1 ? 'domain' : 'domains'}${checked ? ` as of ${day(P.meta.checked_on)}: <b>${num(sh)}</b> on Spamhaus, <b>${num(su)}</b> on SURBL.${sites.length ? ' ' + cap(nameList(sites, 'and', 9)) + '.' : ''}` : '. Step 2 (check_domains.py) has not run yet, so the records, blocklists and websites are not checked.'}</p>
      <div class="cols">
        ${sec('Does a listing cost replies?', 'Plain rates across everything shown. The blocklist lines on Today compare listed and unlisted domains inside the same campaigns, which is the fairer test.', `${PATHS.length > 1 ? legend(PATHS) : ''}<div class="chart" id="do-listing"></div>
          ${more('Show as a table', miniTable({ cols: ['Sending domain', 'Google: contacts', 'Reply rate', ...(any ? ['Systems not getting through: contacts', 'Reply rate', 'Refused outright'] : [])], rows: byListing.map(r => [r.l, r.g.n, rate(r.g), ...(any ? [r.f.n, rate(r.f), pct(r.f.block, r.f.n, 1)] : [])]) }))}`)}
        ${sec('Share of sending domains on a blocklist, by day', '', dates.length > 1 ? `${legend(histSeries)}<div class="chart" id="do-hist"></div>` : `<p class="muted">${dates.length ? `Checks began on ${dayYear(dates[0])}.` : 'No check has run yet.'} One row per domain is kept for every day you run this, so from the second day a line appears here and a new listing shows up the day it happens.</p>${dates.length ? `<p class="muted" style="margin-top:8px">Today: ${histSeries.map(sr => { const p = sr.pts.get(dates[0]); return p ? `${esc(sr.name.replace('On ', ''))} ${(100 * p.v).toFixed(0)}% (${esc(p.sub)})` : ''; }).filter(Boolean).join(', ')}.</p>` : ''}`)}
      </div>
      ${sec('Every sending domain', '', `<div class="tools">${search('do-q', 'Find a domain')}
          <label><input type="checkbox" id="do-listed"${typed['do-listed'] ? ' checked' : ''}> On a blocklist only</label><label><input type="checkbox" id="do-sent"${typed['do-sent'] ? ' checked' : ''}> Has sent campaign email only</label></div><div id="do-table"></div>`)}`;
    hbars($('#do-listing'), { label: 'Reply rate by blocklist status of the sending domain', series: PATHS, fmt: v => (100 * v).toFixed(2) + '%',
      rows: byListing.map(r => ({ label: r.l, vals: [bar(r.g, r.l + ', from Google'), ...(any ? [bar(r.f, r.l + ', from systems not getting through')] : [])] })) });
    if (dates.length > 1) lines($('#do-hist'), { xs: dates, xfmt: (d, long) => (long ? dayYear(d) : day(d)), series: histSeries, fmt: v => (100 * v).toFixed(0) + '%', axisFmt: pctAxis, label: 'Share of sending domains listed on Spamhaus and SURBL by day', height: 240 });
    // a rate needs 50 contacts behind it; under that the plain count is shown
    const few = (r, n) => (!n ? '–' : n < 50 ? `<span class="of">${num(r)} of ${num(n)}</span>` : `${pct(r, n)} <span class="of">of ${num(n)}</span>`);
    const listed = (v, since, first) => (v === 1 ? `${stateTag('watch', 'Listed')} <span class="of">${since && since !== first ? 'since ' + day(since) : ''}</span>` : v === 0 ? 'No' : '<span class="of">Not checked</span>');
    // SPF and DMARC are read from the domain itself. DKIM sits under a name only the mail host knows, so "not found" means not under the usual names.
    const gaps = d => [d.spf === 0 ? 'no SPF' : '', d.dkim === 0 ? 'DKIM not found' : '', d.dmarc === 'missing' ? 'no DMARC' : ''].filter(Boolean);
    const records = d => (d.spf == null && d.dkim == null && !d.dmarc ? '<span class="of">Not checked</span>' : gaps(d).length ? stateTag('watch', cap(gaps(d).join(', '))) : `${[d.spf === 1 ? 'SPF' : '', d.dkim === 1 ? 'DKIM' : '', d.dmarc ? 'DMARC' : ''].filter(Boolean).join(', ')} <span class="of">${esc(d.dmarc || '')}${d.dkim == null ? ' · DKIM not seen, check with your host' : ''}</span>`);
    const draw = () => {
      const q = typedIn('do-q'), onlyListed = typed['do-listed'] = $('#do-listed').checked, onlySent = typed['do-sent'] = $('#do-sent').checked;
      dataTable($('#do-table'), { id: 'domains', sort: ['n', -1], limit: 80,
        rows: doms.filter(d => (!q || (d.domain + ' ' + (d.forward || '') + ' ' + d.workspace).toLowerCase().includes(q)) && (!onlyListed || d.spamhaus === 1 || d.surbl === 1) && (!onlySent || d.n > 0)), cols: [
          ...wsCol(),
          { k: 'domain', label: 'Domain' },
          { k: 'host', label: 'Host' },
          { k: 'registered', label: 'Registered', fmt: d => dayYear(d.registered) },
          { k: 'added', label: 'Mailboxes added', wrap: true, fmt: d => day(d.added) },
          { k: 'records', label: 'Records', title: 'SPF and DMARC are read from the domain. DKIM is looked for under the names Google and Microsoft use, so "not found" on another host does not prove it is missing. The word after DMARC is its policy.', sort: d => gaps(d).length, fmt: records },
          { k: 'forward', label: 'Website', wrap: true, title: 'What a visitor to the sending domain itself gets', sort: d => site(d) || null, fmt: d => (site(d) ? esc(site(d)) : '<span class="of">Not checked</span>') },
          { k: 'spamhaus', label: 'Spamhaus', sort: d => (d.spamhaus == null ? null : -d.spamhaus), fmt: d => listed(d.spamhaus, d.sh_since, d.first_checked) },
          { k: 'surbl', label: 'SURBL', sort: d => (d.surbl == null ? null : -d.surbl), fmt: d => listed(d.surbl, d.su_since, d.first_checked) },
          { k: 'hm', label: 'Warm-up score: Microsoft, Google', num: true, wrap: true, title: "PlusVibe's 7-day score: the share of this domain's warm-up mail that reached the inbox at Microsoft and at Google. Sorts by the Microsoft score.", fmt: d => (d.hm == null && d.hg == null ? '–' : `${d.hm == null ? '–' : d.hm.toFixed(0)} <span class="of">and</span> ${d.hg == null ? '–' : d.hg.toFixed(0)}`) },
          { k: 'n', label: 'Contacts', num: true, fmt: d => num(d.n) },
          { k: 'g', label: 'From Google', num: true, wrap: true, sort: d => (d.g_n >= 50 ? d.g_r / d.g_n : null), fmt: d => few(d.g_r, d.g_n) },
          ...(any ? [{ k: 'f', label: 'From systems not getting through', num: true, wrap: true, sort: d => (d.f_n >= 50 ? d.f_r / d.f_n : null), fmt: d => few(d.f_r, d.f_n) }] : []),
          { k: 'block', label: 'Refused outright', num: true, wrap: true, sort: d => (d.n ? d.block / d.n : null), fmt: d => pct(d.block, d.n, 1) },
        ] });
    };
    $('#do-q').oninput = draw; $('#do-listed').onchange = draw; $('#do-sent').onchange = draw;
    draw();
  },

  mailboxes(el) {
    const mb = mailboxes.filter(passMailbox), health = objs(P.health).filter(passMailbox);
    if (!mb.length) return nothing(el, mailboxes.length ? 'No mailbox matches these filters.' : 'No mailboxes in PlusVibe yet.');
    const keys = [...new Set(mb.map(m => m.workspace + '\u0001' + m.host))];
    const list = keys.map(k => {
      const [workspace, host] = k.split('\u0001'), r = mb.filter(m => m.workspace === workspace && m.host === host), h = health.find(x => x.workspace === workspace && x.host === host) || {};
      const n = f => r.filter(f).reduce((a, m) => a + m.n, 0);
      return { workspace, host, n: n(() => true), active: n(m => m.status === 'ACTIVE'), down: n(m => m.status !== 'ACTIVE'), cold: n(m => m.status === 'ACTIVE' && m.warmup !== 'ACTIVE'),
        cap: r.filter(m => m.status === 'ACTIVE').reduce((a, m) => a + (m.daily_limit || 0), 0), hm: h.microsoft, hg: h.google, lowM: h.low_microsoft || 0, lowG: h.low_google || 0,
        first: r.map(m => m.first_added).filter(Boolean).sort()[0], last: r.map(m => m.last_added).filter(Boolean).sort().pop() };
    });
    const problems = objs(P.mailbox_problems).filter(passMailbox), restricted = objs(P.restricted).filter(passMailbox);
    const total = k => list.reduce((a, r) => a + r[k], 0);
    el.innerHTML = `
      <p class="standfirst" style="margin-top:0"><b>${num(total('n'))}</b> sending ${total('n') === 1 ? 'mailbox' : 'mailboxes'} as of ${day(P.meta.pulled_at)}. <b>${num(total('down'))}</b> ${total('down') === 1 ? 'is' : 'are'} disconnected or in error, <b>${num(total('cold'))}</b> ${total('cold') === 1 ? 'is' : 'are'} connected with warm-up off. The connected ones can send ${num(total('cap'))} campaign emails a day.</p>
      ${sec(multi ? 'By workspace and host' : 'By host', "Warm-up scores are PlusVibe's own: the share of warm-up mail that reached the inbox over the last 7 days.", '<div id="mb-sum"></div>')}
      ${restricted.length ? sec('Mailboxes Microsoft has refused as a bad sender', 'Bounces that say "bad outbound sender" or that the tenant hit its sending limit.', '<div id="mb-res"></div>') : ''}
      ${sec('Mailboxes that need attention', 'Disconnected, in error, or connected with warm-up off.', '<div id="mb-prob"></div>')}
      <p class="foot-note">For each mailbox, sending domain or tag over time, see Results, By sender.</p>`;
    dataTable($('#mb-sum'), { id: 'mbsum', sort: ['n', -1], rows: list, cols: [
      ...wsCol(), { k: 'host', label: 'Host' },
      { k: 'n', label: 'Mailboxes', num: true, fmt: r => num(r.n) },
      { k: 'active', label: 'Connected', num: true, fmt: r => num(r.active) },
      { k: 'down', label: 'Broken', num: true, wrap: true, fmt: r => (r.down ? stateTag('act', num(r.down)) : '–') },
      { k: 'cold', label: 'Warm-up off', num: true, wrap: true, fmt: r => (r.cold ? stateTag('watch', num(r.cold)) : '–') },
      { k: 'cap', label: 'Daily sending room', num: true, wrap: true, fmt: r => num(r.cap) },
      { k: 'hm', label: 'Warm-up score into Microsoft', num: true, wrap: true, fmt: r => (r.hm == null ? '–' : (+r.hm).toFixed(1)) },
      { k: 'lowM', label: 'Scoring under 90', num: true, wrap: true, fmt: r => (r.lowM ? num(r.lowM) : '–') },
      { k: 'hg', label: 'Warm-up score into Google', num: true, wrap: true, fmt: r => (r.hg == null ? '–' : (+r.hg).toFixed(1)) },
      { k: 'lowG', label: 'Scoring under 90', num: true, wrap: true, fmt: r => (r.lowG ? num(r.lowG) : '–') },
      { k: 'first', label: 'Added', fmt: r => (r.first === r.last ? day(r.first) : `${day(r.first)} to ${day(r.last)}`) },
    ] });
    if (restricted.length) dataTable($('#mb-res'), { id: 'mbres', sort: ['n', -1], rows: restricted, cols: [
      ...wsCol(), { k: 'mailbox', label: 'Mailbox', long: true }, { k: 'host', label: 'Host' },
      { k: 'n', label: 'Bounces', num: true, fmt: r => num(r.n) }, { k: 'last_seen', label: 'Most recent', fmt: r => day(r.last_seen) },
    ] });
    dataTable($('#mb-prob'), { id: 'mbprob', sort: ['changed', -1], limit: 40, rows: problems, empty: 'Every mailbox is connected and warming.', cols: [
      ...wsCol(), { k: 'email', label: 'Mailbox', long: true }, { k: 'host', label: 'Host' },
      { k: 'status', label: 'Connection', fmt: r => (r.status === 'ACTIVE' ? 'Connected' : stateTag('act', r.status ? r.status.charAt(0) + r.status.slice(1).toLowerCase() : 'Unknown')) },
      { k: 'warmup', label: 'Warm-up', fmt: r => (r.warmup === 'ACTIVE' ? 'On' : stateTag('watch', 'Off')) },
      { k: 'added', label: 'Added', fmt: r => day(r.added) },
      { k: 'changed', label: 'Last changed', title: 'When PlusVibe last updated this mailbox: for one in error, usually the day it broke', fmt: r => day(r.changed) },
    ] });
  },
};

// ---------- page ----------
const TABS = [['today', 'Today'], ['results', 'Results'], ['setup', 'Setup'], ['diagnosis', 'Diagnosis']];
function render() {
  if (!hasOwn(VIEWS, state.tab)) state.tab = 'today';
  const todo = P.flags.filter(f => f.severity === 'act' && f.role !== 'headline').length;
  $('#nav').innerHTML = TABS.map(([k, l]) => `<a href="#tab=${k}" data-tab="${k}"${state.tab === k ? ' aria-current="page"' : ''}>${l}${k === 'today' && todo ? `<span class="n" title="Things to do">${todo}</span>` : ''}</a>`).join('');
  hideTip();
  const el = $('#view');
  el.className = 'wrap' + (state.tab === 'results' || state.tab === 'setup' ? ' wide' : '');
  el.innerHTML = '';
  VIEWS[state.tab](el);
}

const RERUN = 'In the dashboard folder run <code>python3 run.py</code>, then reload this page.';
function header() {
  const pulled = new Date(P.meta.pulled_at), hours = (Date.now() - pulled.getTime()) / 36e5;
  $('#asof').textContent = `Data from ${pulled.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}`;
  $('#asof').title = `Read from PlusVibe at that time.${P.meta.checked_on ? ` Domains checked ${day(P.meta.checked_on)}.` : ''} To refresh: python3 run.py`;
  const stale = $('#stale');
  if (hours > 36) {
    stale.hidden = false;
    stale.innerHTML = `These numbers are ${Math.floor(hours / 24)} ${Math.floor(hours / 24) === 1 ? 'day' : 'days'} old. ${RERUN}`;
  }
}

function theme(set) {
  const forced = new URLSearchParams(location.search).get('theme');
  let saved = null;
  try { saved = localStorage.getItem('theme'); } catch (e) { /* storage can be blocked */ }
  const cur = set || forced || saved || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  document.documentElement.dataset.theme = cur;
  $('#theme').textContent = cur === 'dark' ? 'Light' : 'Dark';
  if (set) { try { localStorage.setItem('theme', set); } catch (e) { /* ignore */ } }
}

async function start() {
  theme();
  $('#theme').onclick = () => theme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
  let said = 'The dashboard server did not answer. In the dashboard folder run <code>python3 serve.py</code>, then reload this page.';
  try {
    const r = await fetch('/api/data', { cache: 'no-store' });
    said = 'The dashboard document could not be read. ' + RERUN;
    const j = await r.json();
    if (!r.ok || j.error) { said = `${esc(j.error || 'The server answered ' + r.status + '.')} Then reload this page.`; throw new Error(said); }
    prepare(j);
  } catch (e) {
    console.error(e);
    $('#asof').textContent = '';
    $('#view').innerHTML = `<h1 class="pagehead">No numbers to show yet</h1><p class="standfirst">${said}</p>`;
    return;
  }
  readHash();
  header();
  document.addEventListener('click', e => {
    const a = e.target.closest('a[data-tab], a[data-sub], a.name');
    if (!a) return;
    e.preventDefault();
    if (a.dataset.sub) go({ sub: a.dataset.sub, pick: '' });
    else go({ tab: a.dataset.tab || 'today', sub: '', pick: '' });
  });
  addEventListener('popstate', () => { readHash(); render(); });
  addEventListener('hashchange', () => { readHash(); render(); });
  let timer;
  addEventListener('resize', () => { clearTimeout(timer); timer = setTimeout(render, 150); });
  render();
}
start();
})();
