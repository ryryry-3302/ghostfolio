'use strict';

const state = {
  range: 'max', start: null, end: null, currency: 'SGD', fx: 'ecb', charts: {},
  bench: { mode: 'value', hidden: new Set(), feeFixed: 0, feePct: 0, whole: false, dividends: 'reinvest', data: null }
};
// Colour follows the entity, never its rank (validated categorical slots; slot 1 = your portfolio).
const SERIES_SLOT = { actual: 1, swrd: 2, voo: 3, qqq: 4, es3: 5, vwra: 6, vt: 7 };
const seriesColor = (id) => (SERIES_SLOT[id] ? css(`--series-${SERIES_SLOT[id]}`) : css('--muted'));
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const fmtMoney = (v, ccy) =>
  v == null ? '–' : new Intl.NumberFormat(undefined, { style: 'currency', currency: ccy, maximumFractionDigits: 0 }).format(v);
const fmtPct = (v, digits = 2) =>
  v == null ? '–' : `${v >= 0 ? '+' : ''}${(v * 100).toFixed(digits)}%`;
const signClass = (v) => (v == null ? '' : v >= 0 ? 'pos' : 'neg');

// Served under /analytics/ by the gateway (or at / when run standalone).
const BASE = location.pathname.replace(/\/[^/]*$/, '');
// Ghostfolio keeps its login (a JWT) in browser storage on this same origin; reusing it means
// no second sign-in. The analytics API verifies it with the same secret Ghostfolio uses.
const gfToken = () => {
  try { return sessionStorage.getItem('auth-token') || localStorage.getItem('auth-token'); } catch (_) { return null; }
};

async function api(path, opts = {}) {
  const headers = opts.body ? { 'Content-Type': 'application/json' } : {};
  const token = gfToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(BASE + path, {
    credentials: 'same-origin',
    ...opts,
    headers
  });
  if (res.status === 401) {
    showLogin();
    throw new Error('Not signed in');
  }
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (_) { /* ignore */ }
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return res.status === 204 ? null : res.json();
}

function showLogin() {
  $('#app').hidden = true;
  $('#logout').hidden = true;
  $('#login').hidden = false;
}

function showApp() {
  $('#login').hidden = true;
  $('#app').hidden = false;
  $('#logout').hidden = Boolean(gfToken());
}

// ---------------- period handling ----------------
function rangeDates() {
  const today = new Date();
  const iso = (d) => d.toISOString().slice(0, 10);
  const back = (years) => { const d = new Date(today); d.setFullYear(d.getFullYear() - years); return iso(d); };
  switch (state.range) {
    case 'ytd': return { start: `${today.getFullYear() - 1}-12-31`, end: iso(today) };
    case '1y': return { start: back(1), end: iso(today) };
    case '3y': return { start: back(3), end: iso(today) };
    case '5y': return { start: back(5), end: iso(today) };
    case 'custom': return { start: state.start, end: state.end };
    default: return { start: null, end: iso(today) };
  }
}

// ---------------- rendering ----------------
function css(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function downsample(series, max = 700) {
  if (series.length <= max) return series;
  const step = Math.ceil(series.length / max);
  const out = series.filter((_, i) => i % step === 0);
  if (out[out.length - 1] !== series[series.length - 1]) out.push(series[series.length - 1]);
  return out;
}

function lineChart(id, labels, datasets, yFormat) {
  if (state.charts[id]) state.charts[id].destroy();
  const grid = css('--border');
  const text = css('--muted');
  state.charts[id] = new Chart(document.getElementById(id), {
    type: 'line',
    data: { labels, datasets },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { mode: 'index', intersect: false },
      elements: { point: { radius: 0, hoverRadius: 3 }, line: { borderWidth: 2, tension: 0 } },
      plugins: {
        legend: { labels: { color: text, boxWidth: 12 } },
        tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${yFormat(c.parsed.y)}` } }
      },
      scales: {
        x: { ticks: { color: text, maxTicksLimit: 8, autoSkip: true }, grid: { display: false } },
        y: { ticks: { color: text, callback: (v) => yFormat(v) }, grid: { color: grid } }
      }
    }
  });
}

function renderSummary(r) {
  const s = r.summary;
  const ccy = r.params.currency;
  $('#k-value').textContent = fmtMoney(s.value_end, ccy);
  $('#k-value-sub').textContent = `as of ${s.end}`;
  $('#k-flows').textContent = fmtMoney(s.net_flows, ccy);
  $('#k-flows-sub').textContent = s.value_start ? `+ opening value ${fmtMoney(s.value_start, ccy)}` : `since ${s.start}`;
  const gain = $('#k-gain');
  gain.textContent = fmtMoney(s.gain, ccy);
  gain.className = `value ${signClass(s.gain)}`;
  const invested = s.value_start + s.net_flows;
  $('#k-gain-sub').textContent = invested > 0 ? `${fmtPct(s.gain / invested)} of capital` : '';
  const x = $('#k-xirr');
  x.textContent = s.xirr == null ? '–' : `${fmtPct(s.xirr)} p.a.`;
  x.className = `value ${signClass(s.xirr)}`;
  $('#k-xirr-sub').textContent = s.mwr_period_return == null ? '' : `${fmtPct(s.mwr_period_return)} over period`;
  const t = $('#k-twr');
  t.textContent = fmtPct(s.twr_cumulative);
  t.className = `value ${signClass(s.twr_cumulative)}`;
  $('#k-twr-sub').textContent = s.twr_annualized == null ? 'cumulative (not annualized < 1y)' : `cumulative · ${fmtPct(s.twr_annualized)} p.a.`;
  $('#status').textContent = `${s.start} → ${s.end} · ${s.days} days · ${ccy} · FX: ${r.params.fx === 'ecb' ? 'ECB reference rates' : 'Ghostfolio (Yahoo)'}`;
}

function renderCharts(r) {
  const ccy = r.params.currency;
  const ser = downsample(r.series);
  const labels = ser.map((p) => p.date);
  lineChart('c-value', labels, [
    { label: 'Portfolio value', data: ser.map((p) => p.value), borderColor: css('--series-1'), backgroundColor: 'transparent' },
    { label: 'Net invested', data: ser.map((p) => p.net_invested), borderColor: css('--muted'), borderDash: [5, 4], backgroundColor: 'transparent' }
  ], (v) => fmtMoney(v, ccy));
  lineChart('c-twr', labels, [
    { label: 'Portfolio (TWR)', data: ser.map((p) => p.twr_index), borderColor: css('--series-1'), backgroundColor: 'transparent' }
  ], (v) => v.toFixed(1));
}

function cell(text, cls = '') {
  const td = document.createElement('td');
  td.textContent = text;
  if (cls) td.className = cls;
  return td;
}

function renderYears(r) {
  const ccy = r.params.currency;
  const tb = $('#t-years tbody');
  tb.replaceChildren();
  for (const y of r.yearly.slice().reverse()) {
    const tr = document.createElement('tr');
    tr.append(
      cell(`${y.year}${y.partial ? '*' : ''}`),
      cell(fmtMoney(y.value_start, ccy), 'num'),
      cell(fmtMoney(y.net_flows, ccy), 'num'),
      cell(fmtMoney(y.value_end, ccy), 'num'),
      cell(fmtMoney(y.gain, ccy), `num ${signClass(y.gain)}`),
      cell(fmtPct(y.twr_cumulative), `num ${signClass(y.twr_cumulative)}`),
      cell(y.days >= 365 ? fmtPct(y.xirr) : fmtPct(y.mwr_period_return), `num ${signClass(y.xirr)}`)
    );
    tb.append(tr);
  }
}

function heatColor(v) {
  if (v == null) return '';
  const a = Math.min(Math.abs(v) / 0.08, 1) * 0.55 + 0.08;
  return v >= 0 ? `rgba(21, 160, 80, ${a})` : `rgba(220, 38, 38, ${a})`;
}

function renderMonths(r) {
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const head = document.createElement('tr');
  head.append(...['Year', ...months, 'Year'].map((m) => { const th = document.createElement('th'); th.textContent = m; return th; }));
  $('#t-months thead').replaceChildren(head);
  const byYear = {};
  for (const m of r.monthly) {
    const [y, mo] = m.month.split('-');
    (byYear[y] = byYear[y] || {})[Number(mo)] = m;
  }
  const yearly = Object.fromEntries(r.yearly.map((y) => [String(y.year), y]));
  const tb = $('#t-months tbody');
  tb.replaceChildren();
  for (const y of Object.keys(byYear).sort().reverse()) {
    const tr = document.createElement('tr');
    tr.append(cell(y));
    for (let i = 1; i <= 12; i++) {
      const m = byYear[y][i];
      const td = cell(m && m.twr != null ? fmtPct(m.twr, 1) : '', m ? '' : 'empty');
      if (m && m.twr != null) td.style.background = heatColor(m.twr);
      if (m && m.partial) td.title = 'partial month';
      tr.append(td);
    }
    const yr = yearly[y];
    const td = cell(yr ? fmtPct(yr.twr_cumulative, 1) : '');
    if (yr) td.style.background = heatColor(yr.twr_cumulative / 4);
    tr.append(td);
    tb.append(tr);
  }
}

function renderWarnings(r) {
  const items = [...r.warnings];
  if (r.data_quality && r.data_quality.estimated_flow_dates) {
    items.unshift(`${r.data_quality.estimated_flow_dates} of ${r.data_quality.flows} deposit dates are estimates (1st of the month).`);
  }
  $('#warnings-card').hidden = items.length === 0;
  $('#warnings').replaceChildren(...items.map((w) => { const li = document.createElement('li'); li.textContent = w; return li; }));
}

// ---------------- cash flows ----------------
function flowRow(f) {
  const tr = document.createElement('tr');
  tr.dataset.id = f.id;
  const est = document.createElement('td');
  if (f.date_is_estimated) { const t = document.createElement('span'); t.className = 'tag'; t.textContent = 'est.'; est.append(t); }
  const actions = document.createElement('td');
  const wrap = document.createElement('span');
  wrap.className = 'row-actions';
  const edit = document.createElement('button'); edit.className = 'small'; edit.textContent = 'Edit';
  const del = document.createElement('button'); del.className = 'small'; del.textContent = 'Delete';
  wrap.append(edit, del);
  actions.append(wrap);
  tr.append(cell(f.date), cell(Number(f.amount).toLocaleString(undefined, { minimumFractionDigits: 2 }), 'num'),
    cell(f.currency), cell(f.kind), est, cell(f.note || f.source || ''), actions);
  edit.addEventListener('click', () => editRow(tr, f));
  del.addEventListener('click', () => confirmDelete(del, f));
  return tr;
}

function confirmDelete(btn, f) {
  if (btn.dataset.armed) {
    api(`/api/cash-flows/${f.id}`, { method: 'DELETE' }).then(refreshAll).catch(alertError);
    return;
  }
  btn.dataset.armed = '1';
  btn.textContent = 'Confirm';
  setTimeout(() => { delete btn.dataset.armed; btn.textContent = 'Delete'; }, 4000);
}

function editRow(tr, f) {
  const input = (type, value, attrs = {}) => {
    const el = document.createElement('input');
    el.type = type; el.value = value ?? '';
    Object.assign(el, attrs);
    return el;
  };
  const date = input('date', f.date);
  const amount = input('number', f.amount, { step: '0.01', min: '0.01' });
  const ccy = input('text', f.currency, { maxLength: 3, size: 3 });
  const kind = document.createElement('select');
  for (const k of ['DEPOSIT', 'WITHDRAWAL', 'TRANSFER_IN', 'TRANSFER_OUT']) {
    const o = document.createElement('option'); o.textContent = k; o.selected = k === f.kind; kind.append(o);
  }
  const est = input('checkbox', ''); est.checked = f.date_is_estimated;
  const note = input('text', f.note || '', { maxLength: 1000 });
  const save = document.createElement('button'); save.className = 'primary small'; save.textContent = 'Save';
  const cancel = document.createElement('button'); cancel.className = 'small'; cancel.textContent = 'Cancel';
  const tds = [date, amount, ccy, kind, est, note].map((el) => { const td = document.createElement('td'); td.append(el); return td; });
  const act = document.createElement('td'); const w = document.createElement('span'); w.className = 'row-actions'; w.append(save, cancel); act.append(w);
  tr.replaceChildren(...tds, act);
  // Changing the date of an estimated flow usually means it is now known exactly.
  date.addEventListener('change', () => { if (date.value !== f.date) est.checked = false; });
  cancel.addEventListener('click', loadFlows);
  save.addEventListener('click', () => {
    api(`/api/cash-flows/${f.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ date: date.value, amount: Number(amount.value), currency: ccy.value.toUpperCase(),
        kind: kind.value, date_is_estimated: est.checked, note: note.value || null })
    }).then(refreshAll).catch(alertError);
  });
}

async function loadFlows() {
  const { cash_flows } = await api('/api/cash-flows');
  $('#t-flows tbody').replaceChildren(...cash_flows.slice().reverse().map(flowRow));
}

function alertError(e) {
  $('#status').textContent = `Error: ${e.message}`;
}

// ---------------- benchmarks ----------------
async function loadBenchmarks() {
  const { start, end } = rangeDates();
  const b = state.bench;
  const p = new URLSearchParams({ currency: state.currency, fx: state.fx, fee_fixed: b.feeFixed,
    fee_pct: b.feePct / 100, fractional: !b.whole, dividends: b.dividends });
  if (start) p.set('start', start);
  if (end) p.set('end', end);
  b.data = await api(`/api/benchmarks?${p}`);
  renderBenchmarks();
}

function sampleIndices(n, max = 700) {
  const step = Math.max(1, Math.ceil(n / max));
  const idx = [];
  for (let i = 0; i < n; i += step) idx.push(i);
  if (idx[idx.length - 1] !== n - 1) idx.push(n - 1);
  return idx;
}

function toggleHidden(id) {
  const h = state.bench.hidden;
  if (h.has(id)) {
    h.delete(id);
  } else {
    h.add(id);
  }
  return !h.has(id);
}

function renderBenchToggles(data) {
  const box = $('#bench-toggles');
  if (box.childElementCount === data.benchmarks.length) return;
  box.replaceChildren(...data.benchmarks.map((bm) => {
    const btn = document.createElement('button');
    btn.className = 'toggle';
    btn.dataset.id = bm.id;
    btn.setAttribute('aria-pressed', String(!state.bench.hidden.has(bm.id)));
    btn.title = bm.description || bm.symbol;
    const sw = document.createElement('span');
    sw.className = 'swatch line';
    sw.style.background = seriesColor(bm.id);
    btn.append(sw, document.createTextNode(`${bm.name} · ${bm.symbol}`));
    btn.addEventListener('click', () => {
      btn.setAttribute('aria-pressed', String(toggleHidden(bm.id)));
      renderBenchmarks();
    });
    return btn;
  }));
}

function renderBenchmarks() {
  const data = state.bench.data;
  if (!data) return;
  const ccy = data.params.currency;
  const mode = state.bench.mode;
  renderBenchToggles(data);
  $('#bench-explain').textContent = mode === 'value'
    ? 'What your portfolio would be worth if each deposit (same dates, same amounts) had gone into the benchmark instead. Dividends are reinvested net of withholding tax.'
    : 'Time-weighted total return (growth of 100), independent of when you deposited: compares how well the money was invested, not how much you added.';
  const idx = sampleIndices(data.dates.length);
  const pick = (arr) => idx.map((i) => arr[i]);
  const key = mode === 'value' ? 'value' : 'twr_index';
  const datasets = [{ label: 'Your portfolio', data: pick(data.actual[key]), borderColor: seriesColor('actual'),
    backgroundColor: 'transparent', borderWidth: 2.5 }];
  for (const bm of data.benchmarks) {
    if (state.bench.hidden.has(bm.id)) continue;
    datasets.push({ label: `${bm.name} (${bm.symbol})`, data: pick(bm.series[key]), borderColor: seriesColor(bm.id),
      backgroundColor: 'transparent', borderWidth: 1.5 });
  }
  if (mode === 'value') {
    datasets.push({ label: 'Net invested', data: pick(data.actual.net_invested), borderColor: css('--muted'),
      borderDash: [5, 4], borderWidth: 1.5, backgroundColor: 'transparent' });
  }
  lineChart('c-bench', pick(data.dates), datasets, mode === 'value' ? (v) => fmtMoney(v, ccy) : (v) => v.toFixed(1));

  const s = data.actual.summary;
  const row = (id, name, cells, cls = '') => {
    const tr = document.createElement('tr');
    if (cls) tr.className = cls;
    const sw = document.createElement('td');
    const dot = document.createElement('span');
    dot.className = 'swatch';
    dot.style.background = seriesColor(id);
    sw.append(dot);
    tr.append(sw, cell(name), ...cells);
    if (id !== 'actual' && state.bench.hidden.has(id)) tr.classList.add('muted');
    return tr;
  };
  const rows = [row('actual', 'Your portfolio', [
    cell(fmtMoney(s.value_end, ccy), 'num'), cell(fmtPct(s.xirr), `num ${signClass(s.xirr)}`),
    cell('–', 'num'), cell('–', 'num'),
    cell(fmtPct(s.twr_cumulative), `num ${signClass(s.twr_cumulative)}`),
    cell(fmtPct(s.twr_annualized), `num ${signClass(s.twr_annualized)}`)], 'actual')];
  for (const bm of data.benchmarks) {
    const m = bm.simulation;
    const v = bm.vs_actual || {};
    const a = bm.twr_method_a;
    const pp = v.xirr_difference_pp;
    const diff = v.value_difference;
    rows.push(row(bm.id, `${bm.name} · ${bm.symbol}`, [
      cell(fmtMoney(m.value_end, ccy), 'num'), cell(fmtPct(m.xirr), `num ${signClass(m.xirr)}`),
      cell(diff == null ? '–' : `${diff >= 0 ? '+' : ''}${fmtMoney(diff, ccy)}`, `num ${signClass(diff)}`),
      cell(pp == null ? '–' : `${pp >= 0 ? '+' : ''}${pp.toFixed(2)} pp`, `num ${signClass(pp)}`),
      cell(fmtPct(a.cumulative), `num ${signClass(a.cumulative)}`),
      cell(fmtPct(a.annualized), `num ${signClass(a.annualized)}`)]));
  }
  $('#t-bench tbody').replaceChildren(...rows);

  const notes = [];
  const pr = data.params;
  if (pr.opening_value) {
    notes.push(`Each benchmark starts with your portfolio's value on ${pr.start} (${fmtMoney(pr.opening_value, ccy)}), then receives the same deposits.`);
  }
  notes.push(`Assumptions: ${pr.fee_fixed || pr.fee_pct ? `fees ${pr.fee_fixed} per trade + ${(pr.fee_pct * 100).toFixed(2)}%` : 'no trading fees'}, `
    + `${pr.fractional ? 'fractional shares' : 'whole shares (remainder kept as cash)'}, dividends ${pr.dividends === 'reinvest' ? 'reinvested on the ex-date' : 'added to the next deposit'}. `
    + 'Deposits buy at the next available close; US-domiciled funds lose 30% of dividends to withholding tax; '
    + 'Irish accumulating funds (SWRD, VWRA) have their withholding inside the price; expense ratios are already in fund prices.');
  for (const bm of data.benchmarks) for (const w of bm.warnings) notes.push(w);
  $('#bench-notes').replaceChildren(...notes.map((t) => { const li = document.createElement('li'); li.textContent = t; return li; }));
}

function wireBenchmarks() {
  $$('#bench-mode button').forEach((b) => b.addEventListener('click', () => {
    $$('#bench-mode button').forEach((x) => x.classList.toggle('active', x === b));
    state.bench.mode = b.dataset.mode;
    renderBenchmarks();
  }));
  $('#bench-apply').addEventListener('click', () => {
    const bs = state.bench;
    bs.feeFixed = Math.max(0, Number($('#fee-fixed').value) || 0);
    bs.feePct = Math.max(0, Number($('#fee-pct').value) || 0);
    bs.whole = $('#whole-shares').checked;
    bs.dividends = $('#div-policy').value;
    loadBenchmarks().catch(alertError);
  });
}


// ---------------- net worth ----------------
// Categories are their own entities on this chart: investments keeps "your portfolio" slot 1.
const NW_CATS = [
  { key: 'investments', label: 'Investments', slot: 1 },
  { key: 'cash', label: 'Cash', slot: 3 },
  { key: 'retirement', label: 'Retirement', slot: 7 }
];
const nwColor = (key) => css(`--series-${NW_CATS.find((c) => c.key === key).slot}`);

async function loadNetworth() {
  const { start, end } = rangeDates();
  const p = new URLSearchParams({ currency: state.currency, fx: state.fx });
  if (start) p.set('start', start);
  if (end) p.set('end', end);
  $('#export-networth').href = `api/export/networth.csv?currency=${state.currency}&fx=${state.fx}`;
  renderNetworth(await api(`/api/networth?${p}`));
}

function renderNetworth(n) {
  const ccy = n.params.currency;
  const s = n.summary;
  const share = (v) => (s.total_end ? `${Math.round((v / s.total_end) * 100)}% of total` : '');
  $('#nw-total').textContent = fmtMoney(s.total_end, ccy);
  $('#nw-total-sub').textContent = `as of ${s.end}`;
  for (const c of NW_CATS) {
    $(`#nw-${c.key}`).textContent = fmtMoney(s.by_category_end[c.key], ccy);
    $(`#nw-${c.key}-sub`).textContent = share(s.by_category_end[c.key]);
  }
  $$('#nw-card .swatch[data-cat]').forEach((el) => { el.style.background = nwColor(el.dataset.cat); });
  const sign = (v) => `${v >= 0 ? '+' : ''}${fmtMoney(v, ccy)}`;
  $('#nw-change').textContent = `Since ${s.start}: ${sign(s.change)} — investment gains ${sign(s.investment_gain)}, `
    + `savings and other changes ${sign(s.savings_and_other)}. (No return % here: net worth growth is mostly saving, `
    + 'see XIRR above for the investment return.)';

  const idx = sampleIndices(n.dates.length);
  const pick = (arr) => idx.map((i) => arr[i]);
  const datasets = NW_CATS.map((c, i) => ({
    label: c.label, data: pick(n.series[c.key]), borderColor: nwColor(c.key), backgroundColor: `${nwColor(c.key)}b3`,
    fill: i === 0 ? 'origin' : '-1', borderWidth: 1, stack: 'nw'
  }));
  datasets.push({ label: 'Total', data: pick(n.total), borderColor: css('--text'), backgroundColor: 'transparent',
    borderWidth: 1.5, borderDash: [4, 3], fill: false, stack: 'total' });
  lineChart('c-networth', pick(n.dates), datasets, (v) => fmtMoney(v, ccy));
  const ch = state.charts['c-networth'];
  ch.options.scales.y.stacked = true;
  ch.update();

  const label = { cash: 'Cash', retirement: 'Retirement' };
  $('#t-networth tbody').replaceChildren(...n.accounts.map((a) => {
    const tr = document.createElement('tr');
    const sw = document.createElement('td');
    const dot = document.createElement('span');
    dot.className = 'swatch';
    dot.style.background = nwColor(a.category);
    sw.append(dot);
    tr.append(sw, cell(a.name), cell(label[a.category] || a.category),
      cell(fmtMoney(a.balance, a.currency), 'num'), cell(fmtMoney(a.value, ccy), 'num'), cell(a.as_of));
    return tr;
  }));
  const notes = [...n.warnings];
  notes.push('Balances apply from their date until the next entry. Foreign-currency balances use each day\'s exchange rate. '
    + 'Accounts that hold trades are counted under Investments (their cash is reconstructed from trades and deposits).');
  $('#nw-notes').replaceChildren(...notes.map((t) => { const li = document.createElement('li'); li.textContent = t; return li; }));
}

// ---------------- main ----------------
async function loadPerformance() {
  const { start, end } = rangeDates();
  const p = new URLSearchParams({ currency: state.currency, fx: state.fx });
  if (start) p.set('start', start);
  if (end) p.set('end', end);
  $('#status').textContent = 'Calculating…';
  const r = await api(`/api/performance?${p}`);
  if (!r.summary) { $('#status').textContent = 'No data for this period.'; return; }
  renderSummary(r);
  renderCharts(r);
  renderYears(r);
  renderMonths(r);
  renderWarnings(r);
  $('#export-valuation').href = `api/export/valuation.csv?currency=${state.currency}&fx=${state.fx}`;
}

function refreshAll() {
  return Promise.all([loadPerformance(), loadBenchmarks(), loadNetworth(), loadFlows()]).catch(alertError);
}

function reloadAnalytics() {
  return Promise.all([loadPerformance(), loadBenchmarks(), loadNetworth()]).catch(alertError);
}

function wire() {
  let lang = 'en';
  try { lang = localStorage.getItem('gfa-lang') || 'en'; } catch (_) { /* storage disabled */ }
  $$('.tabs a[data-gf]').forEach((a) => { a.href = a.dataset.gf ? `/${lang}/${a.dataset.gf}` : '/'; });
  $('#login-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    $('#login-error').hidden = true;
    try {
      await api('/api/session', { method: 'POST', body: JSON.stringify({ token: $('#token').value.trim() }) });
      $('#token').value = '';
      showApp();
      refreshAll();
    } catch (err) {
      $('#login-error').textContent = err.message;
      $('#login-error').hidden = false;
    }
  });
  $('#logout').addEventListener('click', async () => { await fetch(`${BASE}/api/session`, { method: 'DELETE' }); showLogin(); });
  $$('#ranges button').forEach((b) => b.addEventListener('click', () => {
    $$('#ranges button').forEach((x) => x.classList.toggle('active', x === b));
    state.range = b.dataset.range;
    reloadAnalytics();
  }));
  $('#apply-range').addEventListener('click', () => {
    if (!$('#start').value || !$('#end').value) return;
    state.range = 'custom'; state.start = $('#start').value; state.end = $('#end').value;
    $$('#ranges button').forEach((x) => x.classList.remove('active'));
    reloadAnalytics();
  });
  $$('#currencies button').forEach((b) => b.addEventListener('click', () => {
    $$('#currencies button').forEach((x) => x.classList.toggle('active', x === b));
    state.currency = b.dataset.ccy;
    reloadAnalytics();
  }));
  $('#fx').addEventListener('change', (e) => { state.fx = e.target.value; reloadAnalytics(); });
  wireBenchmarks();
  $('#add-flow').addEventListener('click', () => {
    const row = $('#new-flow');
    const get = (n) => row.querySelector(`[name=${n}]`);
    if (!get('date').value || !(Number(get('amount').value) > 0)) { alertError(new Error('Date and a positive amount are required')); return; }
    api('/api/cash-flows', {
      method: 'POST',
      body: JSON.stringify({ date: get('date').value, amount: Number(get('amount').value),
        currency: get('currency').value.toUpperCase(), kind: get('kind').value,
        date_is_estimated: get('date_is_estimated').checked, note: get('note').value || null, source: 'manual' })
    }).then(() => { get('date').value = ''; get('amount').value = ''; get('note').value = ''; return refreshAll(); })
      .catch(alertError);
  });
}

wire();
api('/api/me').then(() => { showApp(); refreshAll(); }).catch(() => showLogin());
