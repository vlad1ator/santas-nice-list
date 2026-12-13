/* =====================================================================
 * Luma Orbit Collector  v3.0
 * ---------------------------------------------------------------------
 * Run on any Luma EVENT page (past or upcoming) in desktop Chrome while
 * signed in. Each run ADDS that event to a database kept in this browser:
 *   - event details: title, date, venue, address, price, guest count,
 *     organizer, YOUR status (going / went / waitlist / pending...)
 *   - hosts, with bio + LinkedIn / X / website
 *   - speaker and sponsor sections pulled from the description
 *   - the FULL guest list (names + Luma profile links; no profile visits)
 *   - leaders flagged: hosts, plus guests named in speaker/sponsor text
 *
 * Run it on 1 event or 100, then click "Export CSVs":
 *   luma-events.csv       one row per event
 *   luma-people.csv       everyone, with how many of your events they were at,
 *                         leader flag first, then most frequent
 *   luma-appearances.csv  person x event x role (host / speaker? / guest)
 *
 * Options (set before running):  window.LUMA_OPTS = { guests:false }
 *   guests:false  -> skip the guest list (event + leaders only, fastest)
 * Claude in Chrome reads the result from window.__lumaOrbit
 * ===================================================================== */
(async () => {
  const KEY = 'lumaOrbitDB.v3';
  const OPTS = Object.assign({ guests: true, scrollPauseMs: 900, maxIdleRounds: 6 }, window.LUMA_OPTS || {});
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const load = () => { try { return JSON.parse(localStorage.getItem(KEY)) || { events: {}, people: {} }; } catch { return { events: {}, people: {} }; } };
  const save = (db) => { try { localStorage.setItem(KEY, JSON.stringify(db)); } catch (e) { alert('Storage full: export CSVs, then Clear DB.'); } };
  const db = load();
  const clean = (s) => (s == null ? '' : String(s)).replace(/\s+/g, ' ').trim();

  // ---------- find embedded data ----------
  function nextData() {
    const el = document.querySelector('#__NEXT_DATA__');
    if (!el) return null;
    try { return JSON.parse(el.textContent); } catch { return null; }
  }
  function findKey(node, key, test, depth = 0) {
    if (!node || typeof node !== 'object' || depth > 14) return null;
    if (key in node && (!test || test(node[key]))) return node[key];
    for (const v of Object.values(node)) { const f = findKey(v, key, test, depth + 1); if (f) return f; }
    return null;
  }
  const ld = [...document.querySelectorAll('script[type="application/ld+json"]')]
    .map((s) => { try { return JSON.parse(s.textContent); } catch { return null; } })
    .flat().find((j) => j && /Event/i.test(j['@type'] || '')) || {};
  const nd = nextData();
  const ev = (nd && findKey(nd, 'event', (v) => v && typeof v === 'object' && (v.start_at || v.name))) || {};
  const html = document.documentElement.innerHTML;
  const rx = (re) => (html.match(re) || [])[1] || '';

  // ---------- event fields ----------
  const url = location.origin + location.pathname;
  const title = clean(ev.name || ld.name || document.querySelector('meta[property="og:title"]')?.content || document.title)
    .replace(/\s*·\s*Luma\s*$/i, '');
  const start = ev.start_at || ld.startDate || rx(/"start_at"\s*:\s*"([^"]+)"/);
  const end = ev.end_at || ld.endDate || rx(/"end_at"\s*:\s*"([^"]+)"/);
  const loc = ld.location || {};
  const addrObj = Array.isArray(loc) ? loc[0] : loc;
  const addr = addrObj?.address;
  const address = clean(ev.geo_address_info?.full_address ||
    (typeof addr === 'string' ? addr : [addr?.streetAddress, addr?.addressLocality, addr?.addressRegion].filter(Boolean).join(', ')));
  const venue = clean(addrObj?.name || ev.geo_address_info?.address || '');
  const city = clean(ev.geo_address_info?.city || addr?.addressLocality || '');
  const offers = [].concat(ld.offers || []);
  const prices = offers.map((o) => Number(o.price)).filter((n) => !isNaN(n));
  const price = prices.length ? (Math.max(...prices) === 0 ? 'Free' : `${offers[0].priceCurrency || 'USD'} ${Math.min(...prices) === Math.max(...prices) ? Math.max(...prices) : Math.min(...prices) + '–' + Math.max(...prices)}`) : '';
  const pageText = document.body.innerText || '';
  const going = (pageText.match(/([\d,]+)\s+(Going|Went|Guests|Attended)\b/i) || [])[0] || '';
  const guestCount = ev.guest_count || Number((going.match(/[\d,]+/) || [''])[0].replace(/,/g, '')) || '';

  // description: longest of JSON-LD, embedded data, or the "About Event" block on the page
  let aboutDom = '';
  const aboutHead = [...document.querySelectorAll('h1,h2,h3,h4,div,span')].find((e) => /^about( this)? event$/i.test(e.textContent.trim()));
  if (aboutHead) { let p = aboutHead.parentElement; for (let i = 0; i < 3 && p && p.innerText.length < 200; i++) p = p.parentElement; aboutDom = p?.innerText || ''; }
  const description = [ld.description, ev.description, aboutDom].filter(Boolean).sort((a, b) => b.length - a.length)[0] || '';

  // speaker / sponsor sections pulled out of the description text
  const SECTIONS = {
    speakers: /^(our |featured |meet (the |our )?)?(speakers?|panel(ists?)?|moderat(or|ors|ed by)|fireside( chat)?|featuring|keynotes?|judges?|mentors?|presenters?|line-?up)\b/i,
    sponsors: /^(our |event )?(sponsors?|partners?|supported by|powered by|presented by|in collaboration with|investors?|backed by|thanks to)\b/i,
  };
  const isHead = (l) => { const h = l.replace(/^[^\w]+/, ''); return h.length < 45 && Object.values(SECTIONS).some((r) => r.test(h)); };
  const sections = { speakers: [], sponsors: [] };
  const lines = description.split(/\n/).map((l) => l.trim());
  for (let i = 0; i < lines.length; i++) {
    if (!isHead(lines[i])) continue;
    const head = lines[i].replace(/^[^\w]+/, '');
    const k = SECTIONS.speakers.test(head) ? 'speakers' : 'sponsors';
    const inline = head.split(/:\s*/).slice(1).join(' ').trim();
    const block = inline ? [inline] : [];
    for (let j = i + 1; j < lines.length && j < i + 25; j++) {
      if (!lines[j]) { if (block.length) break; else continue; }
      if (isHead(lines[j])) break;
      block.push(lines[j]);
    }
    if (block.length) sections[k].push(block.join(' | '));
  }

  // your own status for this event
  const STATUS_RE = /(you went|you attended|you('| a)re going|you('| a)re (in|registered)|you('| a)re on the waitlist|on the waitlist|pending approval|registration (approved|pending|declined)|you('| a)re invited|you('| a)re hosting|you hosted|registration closed|event ended)/i;
  const myStatus = clean((pageText.match(STATUS_RE) || [])[0] || '');

  // ---------- hosts ----------
  const linkedin = (h) => !h ? '' : /^https?:/i.test(h) ? h : 'https://www.linkedin.com/' + (/^\/?(in|company)\//.test(h) ? h.replace(/^\//, '') : 'in/' + h.replace(/^@/, ''));
  const social = (base, h) => !h ? '' : /^https?:/i.test(h) ? h : base + h.replace(/^@/, '');
  let hosts = [];
  const ndHosts = nd && findKey(nd, 'hosts', (v) => Array.isArray(v) && v.length && v[0] && v[0].name);
  if (ndHosts) {
    hosts = ndHosts.map((h) => ({
      id: h.api_id || h.username || h.name,
      name: clean(h.name),
      bio: clean(h.bio_short || h.bio),
      linkedin: linkedin(h.linkedin_handle),
      x_twitter: social('https://x.com/', h.twitter_handle),
      instagram: social('https://instagram.com/', h.instagram_handle),
      website: h.website || '',
      luma_profile: `${location.origin}/user/${h.username || h.api_id}`,
    }));
  } else {
    // fallback: user links inside the "Hosted By" block
    const head = [...document.querySelectorAll('div,span,h2,h3,h4')].find((e) => /^hosted by$/i.test(e.textContent.trim()));
    let box = head?.parentElement;
    for (let i = 0; i < 4 && box && !box.querySelector('a[href*="/user/"]'); i++) box = box.parentElement;
    const seen = new Set();
    for (const a of box ? box.querySelectorAll('a[href*="/user/"]') : []) {
      const id = (a.getAttribute('href').match(/\/user\/([^/?#]+)/) || [])[1];
      if (!id || seen.has(id)) continue; seen.add(id);
      hosts.push({ id, name: clean((a.innerText || a.textContent || '').split('\n')[0]) || a.querySelector('img')?.alt || '',
        bio: '', linkedin: '', x_twitter: '', instagram: '', website: '', luma_profile: new URL(a.getAttribute('href'), location.origin).href });
    }
  }
  const organizer = clean([].concat(ld.organizer || []).map((o) => o.name).join('; '));

  // ---------- guest list (names only) ----------
  const guests = new Map();
  let guestNote = 'skipped';
  if (OPTS.guests) {
    const USER_RE = /\/user\/([^/?#]+)/;
    const userLinks = (root) => [...root.querySelectorAll('a[href*="/user/"]')].filter((a) => USER_RE.test(a.getAttribute('href') || ''));
    const dialog = () => [...document.querySelectorAll('[role="dialog"], .lux-modal, [class*="modal"]')].filter((d) => d.offsetParent !== null && userLinks(d).length).pop();
    const harvest = (root) => { for (const a of userLinks(root)) {
      const id = a.getAttribute('href').match(USER_RE)[1];
      if (guests.has(id)) continue;
      const name = clean((a.innerText || a.textContent || '').split('\n')[0]) || a.querySelector('img')?.alt || '';
      guests.set(id, { id, name, luma_profile: new URL(a.getAttribute('href'), location.origin).href.split('?')[0] });
    } };
    if (!dialog()) {
      const cre = /^\s*[\d,.]+\s*k?\+?\s*(going|went|guests?|attending|attended|registered|attendees)\b/i;
      const c = [...document.querySelectorAll('button, a, [role="button"], div, span')]
        .filter((el) => el.offsetParent !== null && el.textContent.length < 60 && cre.test(el.textContent.trim()))
        .sort((x, y) => x.textContent.length - y.textContent.length);
      const el = c.find((x) => x.closest('button, a, [role="button"]')) || c[0];
      if (el) (el.closest('button, a, [role="button"]') || el).click();
      for (let i = 0; i < 20 && !dialog(); i++) await sleep(300);
    }
    const d = dialog();
    if (!d) guestNote = 'guest list not visible';
    else {
      const box = [d, ...d.querySelectorAll('*')].filter((e) => /(auto|scroll)/.test(getComputedStyle(e).overflowY) && e.scrollHeight > e.clientHeight + 20)
        .sort((x, y) => y.scrollHeight - x.scrollHeight)[0] || d;
      let idle = 0, last = -1;
      while (idle < OPTS.maxIdleRounds) {
        harvest(d); box.scrollTop = box.scrollHeight; box.dispatchEvent(new Event('scroll', { bubbles: true }));
        await sleep(OPTS.scrollPauseMs); harvest(d);
        if (guests.size === last) idle++; else { idle = 0; last = guests.size; }
      }
      guestNote = `${guests.size} guests`;
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    }
  }

  // ---------- leaders: hosts + guests named in speaker/sponsor text ----------
  const leaderText = (sections.speakers.join(' ') + ' ' + sections.sponsors.join(' ')).toLowerCase();
  const hostIds = new Set(hosts.map((h) => h.id));
  const hostNames = new Set(hosts.map((h) => h.name.toLowerCase()));

  // ---------- save ----------
  db.events[url] = {
    url, title, start, end, venue, address, city, price, guest_count: guestCount || guests.size || '', organizer,
    my_status: myStatus, guests_collected: guests.size,
    hosts: hosts.map((h) => h.name).join('; '),
    speakers_raw: sections.speakers.join(' || '),
    sponsors_raw: sections.sponsors.join(' || '),
    description: description.slice(0, 6000),
    collected_at: new Date().toISOString(),
  };
  const upsert = (rec, role) => {
    const p = db.people[rec.id] || { id: rec.id, name: rec.name, roles: {}, events: [] };
    for (const k of ['name', 'bio', 'linkedin', 'x_twitter', 'instagram', 'website', 'luma_profile']) if (rec[k]) p[k] = rec[k];
    if (!p.events.includes(url)) p.events.push(url);
    const prev = p.roles[url];
    if (!prev || prev === 'guest') p.roles[url] = role;
    db.people[rec.id] = p;
  };
  for (const h of hosts) upsert(h, 'host');
  let flagged = 0;
  for (const g of guests.values()) {
    const nm = g.name.toLowerCase();
    let role = 'guest';
    if (hostIds.has(g.id) || hostNames.has(nm)) role = 'host';
    else if (nm.split(' ').length >= 2 && leaderText.includes(nm)) { role = 'speaker/sponsor?'; flagged++; }
    upsert(g, role);
  }
  save(db);

  // ---------- export ----------
  const esc = (v) => { const s = v == null ? '' : String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  const toCsv = (rows, cols) => '﻿' + [cols.join(','), ...rows.map((r) => cols.map((c) => esc(r[c])).join(','))].join('\n');
  const dl = (data, name, type = 'text/csv;charset=utf-8') => {
    const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([data], { type })); a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
  };
  function exportAll() {
    const d = load();
    const events = Object.values(d.events).sort((a, b) => (b.start || '').localeCompare(a.start || ''));
    const people = Object.values(d.people).map((p) => {
      const roles = Object.values(p.roles);
      const dates = p.events.map((e) => d.events[e]?.start || '').filter(Boolean).sort();
      return { ...p, events_count: p.events.length, events_hosted: roles.filter((r) => r === 'host').length,
        leader: roles.some((r) => r !== 'guest') ? 'yes' : '', roles: [...new Set(roles)].join('; '),
        first_seen: (dates[0] || '').slice(0, 10), last_seen: (dates.at(-1) || '').slice(0, 10),
        event_titles: p.events.map((e) => d.events[e]?.title || e).join(' | ') };
    }).sort((a, b) => (b.leader > a.leader) - (b.leader < a.leader) || b.events_count - a.events_count);
    const apps = []; for (const p of Object.values(d.people)) for (const e of p.events) apps.push({ person_id: p.id, name: p.name, event_url: e, event_title: d.events[e]?.title || '', event_start: d.events[e]?.start || '', role: p.roles[e] });
    const stamp = new Date().toISOString().slice(0, 10);
    dl(toCsv(events, ['start', 'title', 'my_status', 'city', 'venue', 'address', 'price', 'guest_count', 'guests_collected', 'organizer', 'hosts', 'speakers_raw', 'sponsors_raw', 'url', 'end', 'description', 'collected_at']), `luma-events-${stamp}.csv`);
    setTimeout(() => dl(toCsv(people, ['name', 'leader', 'roles', 'events_count', 'events_hosted', 'first_seen', 'last_seen', 'bio', 'linkedin', 'x_twitter', 'instagram', 'website', 'luma_profile', 'event_titles', 'id']), `luma-people-${stamp}.csv`), 400);
    setTimeout(() => dl(toCsv(apps, ['event_start', 'event_title', 'name', 'role', 'person_id', 'event_url']), `luma-appearances-${stamp}.csv`), 800);
  }

  // ---------- panel ----------
  document.getElementById('luma-orbit-panel')?.remove();
  const nE = Object.keys(db.events).length, nP = Object.keys(db.people).length;
  const panel = document.createElement('div');
  panel.id = 'luma-orbit-panel';
  panel.style.cssText = 'position:fixed;z-index:2147483647;right:16px;bottom:16px;width:310px;padding:12px 14px;background:#111;color:#fff;' +
    'font:13px/1.45 system-ui,sans-serif;border-radius:10px;box-shadow:0 6px 24px rgba(0,0,0,.35)';
  const btn = 'background:#7c3aed;color:#fff;border:0;border-radius:6px;padding:4px 9px;margin:6px 6px 0 0;cursor:pointer;font:12px system-ui';
  panel.innerHTML = `<b>Saved:</b> ${title.slice(0, 60)}<br>` +
    `<span style="opacity:.8">${(start || '').slice(0, 10)} · ${myStatus || 'status not shown'} · ${hosts.length} host(s) · ${guestNote} · ${flagged} named speakers/sponsors on the list</span><br>` +
    `<b>Database:</b> ${nE} events · ${nP} people<br>` +
    `<button id="ll-exp" style="${btn}">Export CSVs</button><button id="ll-copy" style="${btn}">Copy JSON</button>` +
    `<button id="ll-clear" style="${btn};background:#444">Clear DB</button><button id="ll-x" style="${btn};background:#444">×</button>`;
  document.body.appendChild(panel);
  panel.querySelector('#ll-exp').onclick = exportAll;
  panel.querySelector('#ll-copy').onclick = () => navigator.clipboard.writeText(JSON.stringify(load(), null, 1)).then(() => (panel.querySelector('#ll-copy').textContent = 'Copied ✓'));
  panel.querySelector('#ll-clear').onclick = () => { if (confirm('Delete all saved events and people from this browser?')) { localStorage.removeItem(KEY); panel.remove(); } };
  panel.querySelector('#ll-x').onclick = () => panel.remove();

  window.__lumaOrbit = { event: db.events[url], hosts, guests: [...guests.values()], totals: { events: nE, people: nP } };
  return `Saved "${title}" (${(start || '').slice(0, 10)}), status: ${myStatus || 'n/a'}, ${hosts.length} hosts, ${guestNote}, ${flagged} speakers/sponsors flagged. DB: ${nE} events, ${nP} people.`;
})().then((r) => { console.log('[LumaOrbit]', r); return r; });
