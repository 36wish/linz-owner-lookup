const $ = (id) => document.getElementById(id);
const form = $('form');

// ---------------------------------------------------------------- helpers

// Everything from LINZ goes in as text, never as HTML.
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c != null));
  return node;
}

const link = (text, onclick) => el('button', { type: 'button', className: 'link', onclick }, text);
const plural = (n, one, many = one + 's') => `${n} ${n === 1 ? one : many}`;

const running = {}; // newest request of each kind; older ones are cancelled
async function call(kind, body) {
  running[kind]?.abort();
  const { signal } = (running[kind] = new AbortController());
  const res = await fetch('/api/lookup', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal,
  });
  // When the Vercel login has expired, a login page comes back in place of JSON.
  const data = res.headers.get('Content-Type')?.includes('json') ? await res.json() : null;
  if (!data) throw new Error(res.status >= 500 ? 'The lookup took too long or failed. Try a narrower search.'
    : 'Your login may have expired. Reload the page.');
  if (!res.ok) throw new Error(data.error || 'The lookup failed.');
  return data;
}

async function attempt(note, busy, work) {
  note.textContent = busy;
  try {
    note.textContent = (await work()) || '';
  } catch (e) {
    if (e.name === 'AbortError') return; // a newer request owns the message now
    note.textContent = e instanceof TypeError ? 'Could not reach the server.' : e.message;
  }
}

// ---------------------------------------------------------------- search

function showFields() {
  const mode = form.elements.mode.value;
  for (const label of form.querySelectorAll('[data-mode]')) {
    label.hidden = !label.dataset.mode.split(' ').includes(mode);
    label.querySelector('input').disabled = label.hidden;
  }
}
form.addEventListener('change', showFields);
showFields(); // the browser may have restored another choice

form.addEventListener('submit', (e) => {
  e.preventDefault();
  const { limit, ...q } = Object.fromEntries(new FormData(form));
  if (q.mode === 'title') {
    running.search?.abort();
    $('results').replaceChildren();
    openTitle(q.title);
  } else {
    search({ ...q, limit: Number(limit) });
  }
});

function search(q) {
  running.title?.abort();
  $('results').replaceChildren();
  closeProperty();
  attempt($('status'), 'Searching...', async () => {
    const { results, hit_limit } = await call('search', { action: 'search', ...q });
    if (!results.length) return 'No matching properties.';
    showResults(results);
    return `${plural(results.length, 'result')}.` +
      (hit_limit ? ' The search reached its limit, so some are missing. Raise Max results or narrow the search.' : '');
  });
}

function titleLink(titleNo) {
  const b = link(titleNo, () => openTitle(titleNo));
  b.dataset.title = titleNo;
  return b;
}

function showResults(results) {
  $('results').replaceChildren(el('h2', {}, 'Results'), el('ul', {}, ...results.map((r) => {
    const who = r.owners ? r.owners.map((o) => o.owner) : [r.owner];
    const more = who.length > 3 ? ` and ${who.length - 3} more` : '';
    const places = r.addresses?.length ? r.addresses : [r.legal_description || '(no title record)'];
    return el('li', {},
      titleLink(r.title_no), r.land_district ? ` (${r.land_district})` : '',
      el('div', {}, who.slice(0, 3).join(', ') + more || '(no owner listed)'),
      el('div', {}, (r.unit ? `Unit ${r.unit}: ` : '') + places[0] +
        (places.length > 1 ? ` and ${places.length - 1} more` : '')));
  })));
}

// ---------------------------------------------------------------- one property

function closeProperty() {
  running.area?.abort();
  $('property').replaceChildren();
  $('map-box').hidden = true;
}

function openTitle(titleNo, keepView = false) {
  running.search?.abort();
  attempt($('status'), `Loading ${titleNo}...`, async () => {
    const t = await call('title', { action: 'title', title: titleNo });
    for (const b of document.querySelectorAll('[data-title]')) {
      if (b.dataset.title === t.title_no) b.setAttribute('aria-current', 'true');
      else b.removeAttribute('aria-current');
    }
    showProperty(t);
    showOnMap(t, keepView);
  });
}

function showProperty(t) {
  const addresses = t.addresses ?? [];
  const count = t.number_owners != null && t.number_owners !== t.owners.length
    ? ` (title record says ${t.number_owners})` : '';
  $('property').replaceChildren(
    el('h2', {}, `Title ${t.title_no}`),
    el('p', {}, [t.land_district, t.type, t.title_status].filter(Boolean).join(' / ')),
    el('p', {}, t.legal_description || '(no title record)'),
    addresses.length ? el('ul', {}, ...addresses.slice(0, 5).map((a) => el('li', {}, a)),
      addresses.length > 5 ? el('li', {}, `and ${addresses.length - 5} more addresses`) : null) : null,
    el('h2', {}, `Owners: ${t.owners.length}${count}`),
    el('ol', { className: 'owners' }, ...t.owners.map((o) => el('li', {},
      o.company || o.surname ? link(o.owner, () => searchOwner(o)) : o.owner || '(no name)',
      ` share ${o.share || '?'}`))));
}

function searchOwner(o) {
  const f = form.elements;
  f.mode.value = o.company ? 'company' : 'person';
  if (o.company) f.company.value = o.company;
  else { f.surname.value = o.surname; f.first.value = o.first || ''; }
  showFields();
  form.requestSubmit();
}

// ---------------------------------------------------------------- map
// Drawn from LINZ data as plain SVG lines, so no map company sees what is looked up.
// Map units are metres from `origin`, with y pointing down.

const map = $('map');
const SVG = 'http://www.w3.org/2000/svg';
const DEG = 111320; // metres in one degree of latitude
const MAX_SPAN = 0.03; // same as the server's limit
let origin, chosen, chosenView, view, area; // view: centre x, y and metres per pixel

const project = ([lon, lat]) => [
  (((lon - origin[0] + 540) % 360) - 180) * DEG * origin[2], (origin[1] - lat) * DEG];
const unproject = (x, y) => [origin[0] + x / (DEG * origin[2]), origin[1] - y / DEG];

function svg(tag, attrs, text) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text) node.textContent = text;
  return node;
}

const outline = (shape) => shape.flat().map((ring) =>
  'M' + ring.map((p) => project(p).map((v) => v.toFixed(2)).join(' ')).join('L') + 'Z').join('');

function showOnMap(t, keepView) {
  running.area?.abort();
  const points = t.shape.flat(2);
  $('map-box').hidden = !points.length;
  if (!points.length) return;
  if (!keepView) {
    area = null;
    $('parcels').replaceChildren();
    origin = [...points[0], Math.cos(points[0][1] * Math.PI / 180)];
  }
  const xy = points.map(project);
  const [x0, x1, y0, y1] = [0, 1].flatMap((i) => [
    xy.reduce((m, p) => Math.min(m, p[i]), Infinity), xy.reduce((m, p) => Math.max(m, p[i]), -Infinity)]);
  const box = map.getBoundingClientRect();
  chosenView = { x: (x0 + x1) / 2, y: (y0 + y1) / 2,
    scale: Math.max((x1 - x0) / box.width, (y1 - y0) / box.height, 0.05) * 2.5 };
  chosen = t.shape;
  $('chosen').replaceChildren(svg('path', { d: outline(chosen) }));
  if (!keepView) view = { ...chosenView };
  draw();
  loadArea();
}

function draw() {
  const { width, height } = map.getBoundingClientRect();
  if (!width) return;
  const s = view.scale;
  map.setAttribute('viewBox', `${view.x - width * s / 2} ${view.y - height * s / 2} ${width * s} ${height * s}`);
  $('hatch').setAttribute('patternTransform', `rotate(45) scale(${s})`); // same line spacing at any zoom
  drawLabels(width, height);
}

// Labels keep their size on screen, and any that would overlap are left out.
function drawLabels(width, height) {
  const s = view.scale;
  const used = [];
  const out = [];
  const add = (text, [x, y], size, angle = 0) => {
    const px = (x - view.x) / s + width / 2;
    const py = (y - view.y) / s + height / 2;
    const long = text.length * size * 0.6;
    const [c, n] = [Math.abs(Math.cos(angle)), Math.abs(Math.sin(angle))];
    const [w, h] = [(long * c + size * n) / 2 + 2, (long * n + size * c) / 2 + 2];
    if (px < w || py < h || px > width - w || py > height - h) return;
    if (used.some((u) => Math.abs(u[0] - px) < u[2] + w && Math.abs(u[1] - py) < u[3] + h)) return;
    used.push([px, py, w, h]);
    out.push(svg('text', { transform: `translate(${x} ${y}) rotate(${angle * 180 / Math.PI}) scale(${s})`, 'font-size': size }, text));
  };
  for (const r of area?.roads ?? []) {
    // Use the numbers in view, so that a long road's name stays on screen.
    const seen = r.points.filter(([x, y]) =>
      Math.abs(x - view.x) < width * s / 2 && Math.abs(y - view.y) < height * s / 2);
    if (seen.length > 1) add(r.name, ...along(seen));
  }
  if (s < 0.8) for (const p of area?.numbers ?? []) add(p.n, p.at, 11);
  $('labels').replaceChildren(...out);
}

// A road has no line of its own in this data. Its houses sit on both sides, so their
// middle is close to the road and the direction they spread in is the road's direction.
function along(points) {
  const mean = (list, i) => list.reduce((t, p) => t + p[i], 0) / list.length;
  const [mx, my] = [mean(points, 0), mean(points, 1)];
  let [xx, yy, xy] = [0, 0, 0];
  for (const [x, y] of points) { xx += (x - mx) ** 2; yy += (y - my) ** 2; xy += (x - mx) * (y - my); }
  return [[mx, my], 13, Math.atan2(2 * xy, xx - yy) / 2];
}

function loadArea() {
  const { width, height } = map.getBoundingClientRect();
  const [w, h] = [width * view.scale / 2, height * view.scale / 2];
  const [west, south] = unproject(view.x - w, view.y + h);
  const [east, north] = unproject(view.x + w, view.y - h);
  const note = $('map-note');
  if (east - west > MAX_SPAN || north - south > MAX_SPAN) {
    running.area?.abort();
    note.textContent = 'Zoom in to see neighbouring properties.';
    return;
  }
  attempt(note, 'Loading map...', async () => {
    const data = await call('area', { action: 'area', bbox: [west, south, east, north] });
    const roads = new Map();
    const numbers = data.numbers.map((p) => {
      const at = project(p.at);
      if (!roads.has(p.road)) roads.set(p.road, { name: p.road, points: [] });
      roads.get(p.road).points.push(at);
      return { n: p.n, at };
    });
    area = { numbers, roads: [...roads.values()].sort((a, b) => b.points.length - a.points.length) };
    // Largest first, so that small properties are on top and can be clicked.
    const parcels = data.parcels.map((p) => ({ ...p, size: extent(p.shape) })).sort((a, b) => b.size - a.size);
    $('parcels').replaceChildren(...parcels.map((p) => {
      const path = svg('path', { d: outline(p.shape) });
      path.append(svg('title', {}, p.titles.length > 1 ? `${p.titles.length} titles` : p.titles[0]));
      path.titles = p.titles;
      return path;
    }));
    draw();
    return data.cut ? 'Too much to draw here. Zoom in to see everything.' : '';
  });
}

function extent(shape) {
  let [a, b, c, d] = [Infinity, -Infinity, Infinity, -Infinity];
  for (const [x, y] of shape.flat(2)) { a = Math.min(a, x); b = Math.max(b, x); c = Math.min(c, y); d = Math.max(d, y); }
  return (b - a) * (d - c);
}

let settle;
function moved() {
  draw();
  clearTimeout(settle);
  settle = setTimeout(loadArea, 400);
}

function zoom(factor, px = 0, py = 0) { // px, py: pixels from the centre that stay put
  const scale = Math.min(20, Math.max(0.03, view.scale * factor));
  view.x += px * (view.scale - scale);
  view.y += py * (view.scale - scale);
  view.scale = scale;
  moved();
}

const fromCentre = (x, y) => {
  const b = map.getBoundingClientRect();
  return [x - b.left - b.width / 2, y - b.top - b.height / 2];
};

for (const b of document.querySelectorAll('[data-zoom]')) b.addEventListener('click', () => zoom(Number(b.dataset.zoom)));
$('recentre').addEventListener('click', () => { view = { ...chosenView }; moved(); });
map.addEventListener('wheel', (e) => {
  e.preventDefault();
  zoom(2 ** (Math.max(-100, Math.min(100, e.deltaY)) / 200), ...fromCentre(e.clientX, e.clientY));
}, { passive: false });

const fingers = new Map();
let dragged = 0;
map.addEventListener('pointerdown', (e) => {
  if (!fingers.size) dragged = 0;
  fingers.set(e.pointerId, [e.clientX, e.clientY]);
});
window.addEventListener('pointermove', (e) => {
  const old = fingers.get(e.pointerId);
  if (!old) return;
  const now = [e.clientX, e.clientY];
  dragged += Math.hypot(now[0] - old[0], now[1] - old[1]);
  view.x -= (now[0] - old[0]) * view.scale / fingers.size;
  view.y -= (now[1] - old[1]) * view.scale / fingers.size;
  if (fingers.size === 2) {
    const other = [...fingers].find(([id]) => id !== e.pointerId)[1];
    const gap = (p) => Math.max(10, Math.hypot(p[0] - other[0], p[1] - other[1]));
    zoom(gap(old) / gap(now), ...fromCentre((now[0] + other[0]) / 2, (now[1] + other[1]) / 2));
  }
  fingers.set(e.pointerId, now);
  if (dragged > 5) moved();
});
for (const type of ['pointerup', 'pointercancel']) window.addEventListener(type, (e) => fingers.delete(e.pointerId));

$('parcels').addEventListener('click', (e) => {
  const titles = e.target.closest('path')?.titles;
  if (!titles || dragged > 5) return;
  if (titles.length === 1) { openTitle(titles[0], true); return; }
  running.search?.abort();
  running.title?.abort();
  $('results').replaceChildren(el('h2', {}, `${titles.length} titles share this land`),
    el('ul', {}, ...titles.map((t) => el('li', {}, titleLink(t)))));
  $('status').textContent = 'Choose a title from the list.';
});

new ResizeObserver(() => { if (view && !$('map-box').hidden) draw(); }).observe(map);
