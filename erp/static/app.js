// 台灣小公司財務 ERP 前端（無框架，純 JavaScript）。登入與第一次啟動精靈在 gate.js。
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const fmt = n => (n === null || n === undefined || n === '') ? '' :
  (n < 0 ? '-' : '') + Math.abs(Math.round(Number(n))).toLocaleString('zh-TW');
const money = n => `<span class="${n < 0 ? 'neg' : ''}">${fmt(n)}</span>`;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const today = () => new Date().toLocaleDateString('sv-SE');
const TYPE = { asset: '資產', liability: '負債', equity: '權益', revenue: '收入', expense: '費用' };
const CF = { operating: '營業', investing: '投資', financing: '籌資', cash: '現金' };

let ACCTS = [], ACCT_BY = {}, USAGE = {}, SETTINGS = {}, SYNC = {}, MODE = 'expense', REPORT = 'balance';

async function api(path, opts = {}) {
  const res = await fetch('/api/' + path, {
    method: opts.method || 'GET',
    headers: { 'Content-Type': 'application/json' },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json();
  if (res.status === 401 && data.login) { gateCheck(); throw new Error('請重新登入'); }
  if (res.status === 409 && data.setup) { gateCheck(); throw new Error(data.error); }
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}
function toast(msg) { const t = $('#toast'); t.textContent = msg; t.classList.add('show'); setTimeout(() => t.classList.remove('show'), 2200); }
function period() { const s = $('#pStart').value, e = $('#pEnd').value; return `start=${s}&end=${e}`; }
const acctName = c => (ACCT_BY[c] || {}).name || c;

// 金額欄可以打算式：1,200、350*3、=1200/1.05
function calcVal(v) {
  const t = String(v ?? '').replace(/[,，\s]/g, '').replace(/^=/, '').replace(/[×xX]/g, '*').replace(/÷/g, '/');
  if (!t) return 0;
  if (!/^[0-9.+\-*/()]+$/.test(t)) return NaN;
  try { const r = Function('"use strict";return (' + t + ')')(); return isFinite(r) ? Math.round(r * 100) / 100 : NaN; } catch { return NaN; }
}
function bindCalc(inp, after) {
  inp.addEventListener('blur', () => {
    if (!inp.value.trim()) return;
    const v = calcVal(inp.value);
    if (isNaN(v)) { inp.classList.add('bad'); return; }
    inp.classList.remove('bad');
    if (String(v) !== inp.value) { inp.value = v; after && after(); }
  });
}

// ------------------------------------------------------------ 科目輸入框（打代號自動補完／打中文搜尋）
const POP = { inp: null, list: [], hl: -1 };
function acctInput(inp, opts = {}) {
  inp.classList.add('acct-in');
  inp.setAttribute('autocomplete', 'off'); inp.spellcheck = false;
  inp._filter = opts.filter || (() => true);
  if (!inp._nameEl) {
    const wrap = document.createElement('span'); wrap.className = 'acct-wrap';
    inp.replaceWith(wrap); wrap.appendChild(inp);
    const nm = document.createElement('span'); nm.className = 'acct-name'; wrap.appendChild(nm); inp._nameEl = nm;
    inp.addEventListener('focus', () => { inp.select(); openPop(inp); });
    inp.addEventListener('input', e => { inp.dataset.code = ''; inp._nameEl.textContent = ''; openPop(inp, e); });
    inp.addEventListener('keydown', e => popKey(inp, e));
    inp.addEventListener('blur', () => setTimeout(() => { if (POP.inp === inp) closePop(); commitAcct(inp); }, 150));
  }
  setAcct(inp, opts.value ?? inp.value, true);
  return inp;
}
function setAcct(inp, code, silent) {
  const a = ACCT_BY[code];
  inp.value = a ? a.code : (code || '');
  inp.dataset.code = a ? a.code : '';
  inp._nameEl.textContent = a ? a.name + (a.has_children ? '（統制科目）' : '') : (code ? '⚠ 查無此科目' : '');
  inp.classList.toggle('bad', !!code && !a);
  if (!silent) inp.dispatchEvent(new Event('acctchange', { bubbles: true }));
}
const acctVal = inp => inp ? (inp.dataset.code || '') : '';
function acctMatches(inp) {
  const q = inp.value.trim(), f = inp._filter, act = ACCTS.filter(a => a.active);
  if (!q) {
    const used = act.filter(a => f(a) && USAGE[a.code]).sort((a, b) => USAGE[b.code] - USAGE[a.code]).slice(0, 12);
    return used.length ? used : act.filter(a => f(a) && !a.has_children).slice(0, 30);
  }
  if (/^[0-9]/.test(q)) {
    const Q = q.toUpperCase();
    return act.filter(a => a.code.toUpperCase().startsWith(Q)).slice(0, 120);
  }
  const ql = q.toLowerCase();
  return act.filter(a => a.name.toLowerCase().includes(ql) || (a.keywords || '').toLowerCase().includes(ql))
    .sort((a, b) => (f(b) - f(a)) || ((USAGE[b.code] || 0) - (USAGE[a.code] || 0)) || (a.has_children - b.has_children) || a.code.localeCompare(b.code))
    .slice(0, 120);
}
function bestIdx(list, q, f) {
  const ex = list.findIndex(a => a.code.toUpperCase() === q.toUpperCase());
  if (ex >= 0) return ex;
  let best = -1, score = -1;
  list.forEach((a, i) => { const s = (a.has_children ? 0 : 1e7) + (f(a) ? 1e6 : 0) + (USAGE[a.code] || 0); if (s > score) { score = s; best = i; } });
  return best;
}
function openPop(inp, ev) {
  const pop = $('#acctPop');
  POP.inp = inp; POP.list = acctMatches(inp);
  const q = inp.value.trim();
  POP.hl = q ? bestIdx(POP.list, q, inp._filter) : (POP.list.length ? 0 : -1);
  // 打數字時自動補完後面的代號（反白的部分繼續打會被取代）
  if (ev && ev.inputType && ev.inputType.startsWith('insert') && !ev.isComposing && /^[0-9]/.test(q) && POP.hl >= 0
      && inp.selectionStart === inp.value.length) {
    const code = POP.list[POP.hl].code;
    if (code.toUpperCase().startsWith(q.toUpperCase()) && code.length > q.length) {
      inp.value = q + code.slice(q.length);
      inp.setSelectionRange(q.length, code.length);
    }
  }
  if (!POP.list.length) { pop.innerHTML = '<div class="ai none">找不到符合的科目</div>'; }
  else pop.innerHTML = POP.list.map((a, i) => `<div class="ai ${i === POP.hl ? 'hl' : ''} ${a.has_children ? 'grp' : ''} ${inp._filter(a) ? '' : 'dim'} ${a.parent ? 'sub' : ''}" data-i="${i}">
      <span class="c">${a.code}</span><span class="n">${esc(a.name)}</span>${USAGE[a.code] ? `<span class="u">${USAGE[a.code]}</span>` : ''}</div>`).join('');
  const r = inp.getBoundingClientRect();
  pop.style.left = (r.left + window.scrollX) + 'px';
  pop.style.top = (r.bottom + window.scrollY + 2) + 'px';
  pop.style.minWidth = Math.max(320, r.width) + 'px';
  pop.hidden = false;
  $$('.ai[data-i]', pop).forEach(d => d.onmousedown = e => { e.preventDefault(); pickAcct(inp, POP.list[+d.dataset.i]); focusNext(inp); });
  pop.querySelector('.hl')?.scrollIntoView({ block: 'nearest' });
}
function closePop() { $('#acctPop').hidden = true; POP.inp = null; }
function pickAcct(inp, a) { if (a) setAcct(inp, a.code); closePop(); }
function commitAcct(inp) {
  if (inp.dataset.code && inp.value === inp.dataset.code) return;
  const q = inp.value.trim();
  if (!q) { setAcct(inp, ''); return; }
  if (ACCT_BY[q] || ACCT_BY[q.toUpperCase()]) { setAcct(inp, ACCT_BY[q] ? q : q.toUpperCase()); return; }
  const m = acctMatches(inp);
  if (m.length === 1) setAcct(inp, m[0].code); else setAcct(inp, q);
}
function popKey(inp, e) {
  if (e.isComposing || e.keyCode === 229) return;
  const open = POP.inp === inp && !$('#acctPop').hidden;
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault();
    if (!open) return openPop(inp);
    const n = POP.list.length; if (!n) return;
    POP.hl = (POP.hl + (e.key === 'ArrowDown' ? 1 : -1) + n) % n;
    $$('#acctPop .ai').forEach((d, i) => d.classList.toggle('hl', i === POP.hl));
    $('#acctPop .hl')?.scrollIntoView({ block: 'nearest' });
  } else if (e.key === 'Enter' && !(e.ctrlKey || e.metaKey)) {
    e.preventDefault(); e.stopPropagation();
    if (open && POP.hl >= 0 && inp.value.trim()) pickAcct(inp, POP.list[POP.hl]); else { closePop(); commitAcct(inp); }
    if (inp.dataset.code || !inp.value.trim()) focusNext(inp);
  } else if (e.key === 'Tab') {
    if (open && POP.hl >= 0 && inp.value.trim()) pickAcct(inp, POP.list[POP.hl]); else closePop();
  } else if (e.key === 'Escape') { closePop(); }
}

// Enter 跳下一欄
function focusables(scope) {
  return $$('input:not([type=hidden]):not([type=checkbox]):not([type=file]):not([disabled]):not([data-enter-skip]), select, textarea', scope)
    .filter(el => el.offsetParent !== null);
}
function focusNext(el) {
  const f = $('#entryForm');
  if (!f.contains(el)) {   // 表單外（設定頁、銀行明細）：同一列或同一表單的下一欄
    const scope = el.closest('tr') || el.closest('form') || document.body;
    const list = focusables(scope); const i = list.indexOf(el);
    if (i >= 0 && i < list.length - 1) list[i + 1].focus();
    return;
  }
  if (el === f.note) return saveEntry();
  const tr = el.closest('#lineRows tr');
  if (tr) {
    if (el.classList.contains('ld') && el.value.trim()) return $('.lm', tr).focus();
    if (el.classList.contains('lm')) {
      const next = tr.nextElementSibling;
      if (next) return $('.lc', next).focus();
      const t = lineTotals();
      if (Math.abs(t.d - t.c) > 0.005 || !t.d) { addLine(); return $('#lineRows tr:last-child .lc').focus(); }
      return f.description.focus();
    }
  }
  const list = focusables(f); const i = list.indexOf(el);
  if (i >= 0 && i < list.length - 1) list[i + 1].focus();
}
function acctOptions(filter, selected) {
  return ACCTS.filter(a => a.active && filter(a)).map(a =>
    `<option value="${a.code}" ${a.code === selected ? 'selected' : ''}>${a.code} ${esc(a.name)}</option>`).join('');
}
function table(head, rows, opts = {}) {
  const th = head.map((h, i) => `<th class="${(opts.num || []).includes(i) ? 'num' : ''}">${h}</th>`).join('');
  return `<table><thead><tr>${th}</tr></thead><tbody>${rows.join('') || `<tr><td colspan="${head.length}" class="hint">沒有資料</td></tr>`}</tbody></table>`;
}

// ------------------------------------------------------------ 初始化
async function loadMeta() {
  [ACCTS, SETTINGS, USAGE, SYNC] = await Promise.all([api('accounts'), api('settings'), api('accounts/usage'), api('sync/status')]);
  ACCT_BY = Object.fromEntries(ACCTS.map(a => [a.code, a]));
  renderBanner();
  $('#companyName').textContent = SETTINGS.company_name || '台灣小公司財務 ERP';
  $('#companyTax').textContent = SETTINGS.tax_id ? `統一編號 ${SETTINGS.tax_id}` : '';
  document.title = (SETTINGS.company_name || '') + '｜財務 ERP';
  $('#dlCategory').innerHTML = (SETTINGS.categories || '').split(',').filter(Boolean).map(s => `<option>${esc(s.trim())}</option>`).join('');
  $('#dlStatus').innerHTML = (SETTINGS.statuses || '').split(',').filter(Boolean).map(s => `<option>${esc(s.trim())}</option>`).join('');
  const cash = acctOptions(a => a.cf === 'cash', SETTINGS.default_bank_account);
  $('#bankAcct').innerHTML = cash;
  $('[name=default_bank_account]').innerHTML = cash;
}

function renderBanner() {
  const b = $('#banner'), parts = [], s = SYNC;
  document.body.classList.toggle('readonly', !!s.readonly);
  if (s.readonly) parts.push('👀 這台電腦設定為「只看資料」，不能修改。');
  if (s.startup_message && !s._shownStartup) parts.push(esc(s.startup_message));
  if ((s.conflicts || []).length) parts.push(`⚠ ${esc(s.message || '有資料兩邊都改過')}　<button class="ghost small" id="bnConflict">選擇要保留的版本</button>`);
  else if (s.state === 'error') parts.push('⚠ ' + esc(s.message || s.last_error));
  if ((s.others || []).length) parts.push('👥 ' + s.others.map(o => `${esc(o.user || '有人')} 正在「${esc(o.device_name)}」使用`).join('、') + '。兩邊都可以記帳，同步時會自動合併。');
  b.hidden = !parts.length; b.innerHTML = parts.join('<br>');
  $('#bnConflict')?.addEventListener('click', showConflicts);
  renderSyncPill();
}
function renderSyncPill() {
  const s = SYNC, pill = $('#syncPill'), btn = $('#btnSyncNow');
  const on = s.role && s.role !== 'off';
  pill.hidden = btn.hidden = !on;
  if (!on) return;
  const t = (s.last_sync || '').replace('T', ' ').slice(5, 16);
  let txt, cls = '';
  if ((s.conflicts || []).length) { txt = '⚠ 需要選擇版本'; cls = 'warn'; }
  else if (s.state === 'syncing') txt = '⟳ 同步中…';
  else if (s.state === 'error') { txt = '⚠ 同步失敗'; cls = 'warn'; }
  else if (s.dirty) txt = '☁ 有修改待上傳';
  else if (s.cloud_newer) txt = '☁ 雲端有新資料';
  else txt = `☁ 已同步 ${t}`;
  pill.textContent = txt; pill.className = 'pill ' + cls;
  pill.title = [s.message, s.cloud ? `雲端第 ${s.cloud.rev || '?'} 版：${s.cloud.host} ${(s.cloud.updated_at || '').replace('T', ' ')}` : ''].filter(Boolean).join('\n');
}
async function syncNow(choices, mode) {
  const btn = $('#btnSyncNow'); btn.disabled = true; SYNC.state = 'syncing'; renderSyncPill();
  try {
    const before = SYNC.data_rev;
    SYNC = mode ? await api('sync/force', { method: 'POST', body: { mode } })
                : await api('sync/now', { method: 'POST', body: choices ? { choices } : {} });
    if ((SYNC.conflicts || []).length) showConflicts();
    else toast(SYNC.message || '已同步');
    if (SYNC.data_rev !== before) { await loadMeta(); refresh(); }
    renderBanner(); if (current() === 'settings') renderSync();
  } catch (e) { toast('同步失敗：' + e.message); }
  finally { btn.disabled = false; }
}
function showConflicts() {
  const list = SYNC.conflicts || [];
  if (!list.length) return;
  $('#modalBody').innerHTML = `<h3>兩台電腦改到同一筆資料</h3>
    <p class="hint">其他修改都已經可以自動合併，只有下面 ${list.length} 筆需要你決定。沒選的那一邊會被取代，但合併前這台電腦的資料會先備份到 <code>data/backups/</code>。</p>
    <div class="row"><button class="ghost small" id="cfAllL">全部用這台電腦的</button><button class="ghost small" id="cfAllC">全部用雲端的</button></div>
    <table class="tbl"><thead><tr><th>類別</th><th>這台電腦</th><th>雲端（別台電腦）</th></tr></thead><tbody>
    ${list.map((c, i) => `<tr><td>${esc(c.label)}</td>
      <td><label class="check"><input type="radio" name="cf${i}" value="local"> ${esc(c.local)}</label></td>
      <td><label class="check"><input type="radio" name="cf${i}" value="cloud" checked> ${esc(c.cloud)}</label></td></tr>`).join('')}
    </tbody></table>
    <div class="row" style="margin-top:12px"><button class="primary" id="cfGo">合併並上傳</button></div>`;
  $('#modal').hidden = false;
  const all = v => list.forEach((_, i) => { $(`[name=cf${i}][value=${v}]`).checked = true; });
  $('#cfAllL').onclick = () => all('local'); $('#cfAllC').onclick = () => all('cloud');
  $('#cfGo').onclick = async () => {
    const choices = Object.fromEntries(list.map((c, i) => [c.id, $(`[name=cf${i}]:checked`).value]));
    $('#modal').hidden = true;
    await syncNow(choices);
  };
}
async function quitApp() {
  if (!confirm('關閉 ERP？有還沒上傳的修改會先上傳到雲端。')) return;
  await api('app/quit', { method: 'POST' }).catch(() => {});
  document.body.innerHTML = '<div class="gate"><div class="gate-box"><h2>ERP 已關閉</h2><p>修改都已經上傳。可以關掉這個分頁了，下次點兩下 start.command（Windows 是 start.bat）重新開啟。</p></div></div>';
}

function setRange(r) {
  const d = new Date(), y = d.getFullYear(), m = d.getMonth();
  const iso = x => x.toLocaleDateString('sv-SE');
  if (r === 'month') { $('#pStart').value = iso(new Date(y, m, 1)); $('#pEnd').value = iso(new Date(y, m + 1, 0)); }
  if (r === 'year') { $('#pStart').value = `${y}-01-01`; $('#pEnd').value = `${y}-12-31`; }
  if (r === 'all') { $('#pStart').value = ''; $('#pEnd').value = ''; }
  localStorage.setItem('erp-range', JSON.stringify([$('#pStart').value, $('#pEnd').value]));
  refresh();
}

function showTab(name) {
  $$('.tabs button').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  $$('.tab').forEach(t => t.classList.toggle('active', t.id === 'tab-' + name));
  location.hash = name;
  refresh();
}
const current = () => {
  const t = (location.hash || '#overview').slice(1);
  return ME && ME.role === 'viewer' && ['entry', 'bank'].includes(t) ? 'overview' : t;
};

async function refresh() {
  try {
    const t = current();
    if (t === 'overview') await renderOverview();
    if (t === 'entry') await renderRecent();
    if (t === 'journal') await renderJournal();
    if (t === 'trial') await renderTrial();
    if (t === 'bank') await renderBank();
    if (t === 'reports') await renderReport();
    if (t === 'accounts') renderAccounts();
    if (t === 'settings') renderSettings();
  } catch (e) { toast('錯誤：' + e.message); console.error(e); }
}

// ------------------------------------------------------------ 總覽
async function renderOverview() {
  const [o, ents] = await Promise.all([api('reports/overview?' + period()), api('entries?' + period())]);
  OV_ENTRIES = ents.filter(e => e.kind === '支出' || e.kind === '收入' || e.category || e.status);
  const k = (l, v, cls = '') => `<div class="kpi ${cls}"><div class="l">${l}</div><div class="v">${fmt(v)}</div></div>`;
  $('#kpis').innerHTML = k('本期收入', o.total_revenue) + k('本期支出', o.total_expense) +
    k('本期損益', o.net_income, o.net_income < 0 ? 'neg' : 'pos') + k('現金及銀行存款', o.cash, o.cash < 0 ? 'neg' : '') +
    k('應付款項', o.payable) + k('應收款項', o.receivable);
  const totalExp = o.by_category.filter(g => g.kind === '支出').reduce((s, g) => s + g.amount, 0);
  $('#ovCategory').innerHTML = table(['款項分類', '收支', '筆數', '列報金額', '狀態'],
    o.by_category.map(g => `<tr class="drill" data-drill="cat" data-name="${esc(g.name)}" data-kind="${g.kind}" title="點一下列出這些傳票"><td><span class="caret">▸</span>${esc(g.name)}</td><td>${kindTag(g.kind)}</td>
      <td class="num">${g.count}</td><td class="num">${fmt(g.amount)}</td><td>${esc(g.statuses)}</td></tr>`)
      .concat(o.by_category.length ? [`<tr class="grand"><td>累計支出</td><td></td><td></td><td class="num">${fmt(totalExp)}</td><td></td></tr>`] : []),
    { num: [2, 3] });
  $('#ovStatus').innerHTML = table(['款項狀態', '收支', '筆數', '金額'],
    o.by_status.map(s => `<tr class="drill" data-drill="status" data-name="${esc(s.name)}" data-kind="${s.kind}" title="點一下列出這些傳票"><td><span class="caret">▸</span>${/未|待/.test(s.name) ? `<span class="tag warn">${esc(s.name)}</span>` : esc(s.name)}</td>
      <td>${kindTag(s.kind)}</td>
      <td class="num">${s.count}</td><td class="num">${fmt(s.amount)}</td></tr>`), { num: [2, 3] });
  if (o.by_category.some(g => g.kind !== '支出' && g.kind !== '收入'))
    $('#ovCategory').insertAdjacentHTML('beforeend', '<p class="hint">「轉帳」是沒有費用或收入的分錄（例如請別人代墊薪資：借 應付薪資／貸 代墊款），費用已經在原本那筆記過，所以不重複算進累計支出。</p>');
  renderAdvances(o.advances);
  bindDrill($('#ovCategory'), 5); bindDrill($('#ovStatus'), 4);
  renderPending();
  $('#ovMonthly').innerHTML = table(['月份', '收入', '支出', '結餘'],
    o.monthly.map(m => `<tr><td>${m.month}</td><td class="num">${fmt(m.income)}</td><td class="num">${fmt(m.expense)}</td>
      <td class="num">${money(m.income - m.expense)}</td></tr>`), { num: [1, 2, 3] });
  const max = Math.max(1, ...o.expense_by_account.map(i => i.amount));
  $('#ovExpense').innerHTML = table(['科目', '金額', ''],
    o.expense_by_account.sort((a, b) => b.amount - a.amount).map(i => `<tr><td>${esc(i.name)}</td><td class="num">${fmt(i.amount)}</td>
      <td style="width:40%"><div class="bar" style="width:${(i.amount / max * 100).toFixed(1)}%"></div></td></tr>`), { num: [1] });
}

// 待處理款項：狀態含「未」= 未付款／未收款，含「待」= 需要核銷
const isUnpaid = s => /未/.test(s || '');
const isToSettle = s => !isUnpaid(s) && /待/.test(s || '');
function renderPending() {
  const sum = f => {
    const l = OV_ENTRIES.filter(e => f(e.status));
    return { n: l.length, amt: l.reduce((s, e) => s + e.report_amount, 0), names: [...new Set(l.map(e => e.status))].join('、') };
  };
  const u = sum(isUnpaid), t = sum(isToSettle);
  const chip = (k, cls, label, x) => `<div class="pchip ${cls}" data-p="${k}" title="點一下列出明細">
    <span>${label}</span><b>${fmt(x.amt)}</b><small>${x.n} 筆${x.names ? '：' + esc(x.names) : ''}</small></div>`;
  $('#ovPending').innerHTML = chip('unpaid', 'warn', '未付款／未收款', u) + chip('settle', '', '需要核銷', t) +
    '<div class="pdetail" hidden></div>';
  const box = $('#ovPending .pdetail');
  $$('#ovPending .pchip').forEach(c => c.onclick = () => {
    const open = !c.classList.contains('open');
    $$('#ovPending .pchip').forEach(o => o.classList.toggle('open', o === c && open));
    box.hidden = !open;
    if (!open) return;
    const f = c.dataset.p === 'unpaid' ? isUnpaid : isToSettle;
    const list = OV_ENTRIES.filter(e => f(e.status)).sort((a, b) => a.date.localeCompare(b.date) || a.id - b.id);
    box.innerHTML = drillTable(list);
    bindEntryActions(box, list);
  });
}
// 展開的傳票清單：每筆兩行（第一行：傳票、日期、摘要、金額；第二行：對象、分類、狀態、編輯），窄畫面也不會擠成直排
const catTag = c => c ? `<span class="tag cat" title="款項分類">${esc(c)}</span>` : '<span class="tag cat none" title="款項分類">未分類</span>';
const stTag = (s, by) => s ? `<span class="tag ${/未|待/.test(s) ? 'warn' : (by ? 'in' : 'st')}" title="款項狀態">${esc(s)}${by ? ' #' + by : ''}</span>` : '';
function drillTable(list) {
  if (!list.length) return '<p class="hint">沒有資料</p>';
  const items = list.map(e => `<div class="ditem">
      <div class="d1"><span class="did">#${e.id}</span><span class="ddate">${e.date}</span>
        <span class="ddesc">${esc(e.description || '（無摘要）')}</span><span class="damt">${fmt(e.report_amount)}</span></div>
      <div class="d2">${e.counterparty ? `<span class="dwho">${esc(e.counterparty)}</span>` : ''}${e.kind && e.kind !== '支出' && e.kind !== '收入' ? kindTag(e.kind) : ''}${catTag(e.category)}${stTag(e.status, e.settled_by)}
        <button class="ghost small" data-edit="${e.id}">編輯</button></div></div>`);
  const total = list.reduce((s, e) => s + e.report_amount, 0);
  return `<div class="dlist">${items.join('')}<div class="dtotal"><span>合計 ${list.length} 筆</span><b>${fmt(total)}</b></div></div>`;
}

const kindTag = k => `<span class="tag ${k === '支出' ? 'out' : k === '收入' ? 'in' : 'xfer'}">${k}</span>`;

// 代墊款：依代墊人彙總，點一列展開明細
function renderAdvances(a) {
  const box = $('#ovAdvance');
  if (!a || !a.account) { box.innerHTML = '<p class="hint">請先到「設定 → 預設科目」指定代墊款科目。</p>'; return; }
  const ppl = a.people;
  const tot = ppl.reduce((s, p) => s + p.balance, 0);
  box.innerHTML = `<p class="hint">代墊款科目：${esc(a.account)} ${esc(a.account_name)}（含子科目）。代墊人看「列報人／單位」，累計到期末。</p>` +
    table(['代墊人', '代墊', '已還', '未還'], ppl.map((p, i) => `<tr class="drill" data-adv="${i}" title="點一下列出明細">
      <td><span class="caret">▸</span>${p.name === '未填代墊人' ? '<span class="tag cat none">未填代墊人</span>' : esc(p.name)}</td>
      <td class="num">${fmt(p.advanced)}</td><td class="num">${fmt(p.repaid)}</td>
      <td class="num">${p.balance ? `<b>${fmt(p.balance)}</b>` : '0'}</td></tr>`)
      .concat(ppl.length > 1 ? [`<tr class="grand"><td>合計</td><td></td><td></td><td class="num">${fmt(tot)}</td></tr>`] : []), { num: [1, 2, 3] });
  if (ppl.some(p => p.name === '未填代墊人'))
    box.insertAdjacentHTML('beforeend', '<p class="hint">「未填代墊人」是貸方記在代墊款科目、但沒有填列報人的傳票，按「編輯」補上列報人就會歸到那個人。</p>');
  $$('tr[data-adv]', box).forEach(tr => tr.onclick = ev => {
    if (ev.target.closest('button')) return;
    const next = tr.nextElementSibling;
    if (next && next.classList.contains('drill-detail')) { next.remove(); tr.classList.remove('open'); return; }
    const list = ppl[+tr.dataset.adv].items;
    const d = document.createElement('tr'); d.className = 'drill-detail';
    d.innerHTML = `<td colspan="4">${drillTable(list)}</td>`;
    tr.after(d); tr.classList.add('open');
    bindEntryActions(d, list);
  });
  box.querySelectorAll('tr[data-adv]').forEach(tr => tr.classList.add('drill'));
}

// 總覽表格點一列，就在下面展開屬於這一列的傳票
let OV_ENTRIES = [];
function drillList(type, name, kind) {
  return OV_ENTRIES.filter(e => e.kind === kind &&
    (type === 'status' ? (e.status || '（未填）') === name : (e.category || '未分類' + e.kind) === name));
}
function bindDrill(box, cols) {
  $$('tr.drill', box).forEach(tr => tr.onclick = ev => {
    if (ev.target.closest('button')) return;
    const next = tr.nextElementSibling;
    if (next && next.classList.contains('drill-detail')) {
      next.remove(); tr.classList.remove('open'); return;
    }
    const { drill, name, kind } = tr.dataset;
    const list = drillList(drill, name, kind).sort((a, b) => a.date.localeCompare(b.date) || a.id - b.id);
    const d = document.createElement('tr');
    d.className = 'drill-detail';
    d.innerHTML = `<td colspan="${cols}">${drillTable(list)}</td>`;
    tr.after(d); tr.classList.add('open');
    bindEntryActions(d, list);
  });
}

// ------------------------------------------------------------ 快速記帳
const isCash = a => a.cf === 'cash';
const MODES = {
  expense: { main: '費用科目（借方）', other: '付款方式（貸方）',
    mainF: a => a.type === 'expense' || (a.type === 'asset' && !isCash(a)),
    otherF: a => isCash(a) || a.type === 'liability', mainDef: () => '', otherDef: () => SETTINGS.default_bank_account },
  income: { main: '收入科目（貸方）', other: '收款至（借方）',
    mainF: a => a.type === 'revenue' || a.type === 'liability' || a.type === 'equity',
    otherF: a => isCash(a) || (a.type === 'asset' && a.name.includes('應收')), mainDef: () => SETTINGS.acct_income_default, otherDef: () => SETTINGS.default_bank_account },
  pay: { main: '清償的負債（借方）', other: '付款方式（貸方）',
    mainF: a => a.type === 'liability', otherF: isCash, mainDef: () => SETTINGS.acct_ap, otherDef: () => SETTINGS.default_bank_account },
};
const lastAcct = (m, k) => localStorage.getItem(`erp-last-${m}-${k}`);

function setMode(m, keep) {
  MODE = m;
  $$('#modes button').forEach(b => b.classList.toggle('active', b.dataset.mode === m));
  const f = $('#entryForm');
  f.classList.toggle('custom', m === 'custom');
  if (m !== 'custom') {
    const cfg = MODES[m];
    $('#lblMain').textContent = cfg.main; $('#lblOther').textContent = cfg.other;
    acctInput(f.main, { filter: cfg.mainF, value: keep?.main ?? (lastAcct(m, 'main') || cfg.mainDef() || '') });
    acctInput(f.other, { filter: cfg.otherF, value: keep?.other ?? (lastAcct(m, 'other') || cfg.otherDef() || '') });
  } else if (!$('#lineRows').children.length) { addLine(); addLine(); }
  updatePreview();
}

function addLine(l = {}) {
  const tr = document.createElement('tr');
  tr.innerHTML = `<td><input class="lc" placeholder="代號或名稱"></td>
    <td><input class="ld calc" inputmode="decimal" value="${l.debit || ''}"></td>
    <td><input class="lcr calc" inputmode="decimal" value="${l.credit || ''}"></td>
    <td><input class="lm" value="${esc(l.memo || '')}"></td>
    <td><button type="button" class="danger small" tabindex="-1">✕</button></td>`;
  $('button', tr).onclick = () => { tr.remove(); updatePreview(); };
  $('#lineRows').appendChild(tr);
  acctInput($('.lc', tr), { value: l.account_code || '' });
  $$('input', tr).forEach(i => { i.addEventListener('input', updatePreview); i.addEventListener('acctchange', updatePreview); });
  [$('.ld', tr), $('.lcr', tr)].forEach(i => {
    bindCalc(i, updatePreview);
    i.addEventListener('focus', () => {   // 空白行自動帶入差額
      if ($('.ld', tr).value || $('.lcr', tr).value) return;
      const t = lineTotals(), diff = Math.round((t.d - t.c) * 100) / 100;
      if ((diff > 0 && i.classList.contains('lcr')) || (diff < 0 && i.classList.contains('ld'))) { i.value = Math.abs(diff); i.select(); updatePreview(); }
    });
  });
  return tr;
}
function lineTotals() {
  const ls = $$('#lineRows tr');
  return { d: ls.reduce((s, tr) => s + (calcVal($('.ld', tr).value) || 0), 0), c: ls.reduce((s, tr) => s + (calcVal($('.lcr', tr).value) || 0), 0) };
}

function buildLines(forSettle) {
  const f = $('#entryForm');
  if (MODE === 'custom') {
    return $$('#lineRows tr').map(tr => ({ account_code: acctVal($('.lc', tr)) || $('.lc', tr).value.trim(), debit: calcVal($('.ld', tr).value) || 0,
      credit: calcVal($('.lcr', tr).value) || 0, memo: $('.lm', tr).value })).filter(l => l.debit || l.credit);
  }
  const amt = calcVal(f.amount.value) || (forSettle ? 1 : 0);
  if (!amt) return [];
  const main = acctVal(f.main) || f.main.value.trim(), other = acctVal(f.other) || f.other.value.trim();
  if (MODE === 'income') return [{ account_code: other, debit: amt }, { account_code: main, credit: amt }];
  return [{ account_code: main, debit: amt }, { account_code: other, credit: amt }];
}

// ------------------------------------------------------------ 核銷：付清應付款時勾選要沖銷的原始款項
let SETTLE = { key: '', items: [], checked: new Set(), shown: false, timer: null };
function settleAccounts() {
  return [...new Set(buildLines(true).filter(l => l.debit && ACCT_BY[l.account_code]?.type === 'liability').map(l => l.account_code))];
}
function refreshSettle() {
  clearTimeout(SETTLE.timer);
  SETTLE.timer = setTimeout(async () => {
    const accts = settleAccounts(), id = $('#entryForm').id.value;
    const key = accts.join(',') + '|' + id;
    if (key === SETTLE.key) return;
    SETTLE.key = key;
    if (!accts.length) { SETTLE.items = []; SETTLE.shown = false; return drawSettle(); }
    SETTLE.items = await api(`open-items?accounts=${encodeURIComponent(accts.join(','))}${id ? '&entry_id=' + id : ''}`);
    SETTLE.items.forEach(i => i.checked && SETTLE.checked.add(i.id));
    SETTLE.shown = true;
    drawSettle();
  }, 150);
}
function drawSettle() {
  const box = $('#settle'), items = SETTLE.items;
  box.hidden = !SETTLE.shown;
  if (!SETTLE.shown) return;
  if (!items.length) { box.innerHTML = '<span class="hint">這個科目目前沒有待核銷的款項（狀態含「未」或「待」）。</span>'; return; }
  const sum = items.filter(i => SETTLE.checked.has(i.id)).reduce((s, i) => s + i.amount, 0);
  box.innerHTML = `<b>勾選這筆付款要核銷的款項</b>　<span class="hint">存檔後，勾選的款項狀態會改成「已核銷」；刪除這筆付款會自動恢復。</span>
    <label class="check"><input type="checkbox" id="stAll"> 全選</label>
    <table><thead><tr><th></th><th>傳票</th><th>日期</th><th>摘要</th><th>科目</th><th>狀態</th><th class="num">金額</th></tr></thead><tbody>
    ${items.map(i => `<tr><td><input type="checkbox" class="st" data-id="${i.id}" ${SETTLE.checked.has(i.id) ? 'checked' : ''}></td><td>#${i.id}</td><td>${i.date}</td>
      <td>${esc(i.description)}${i.counterparty ? '｜' + esc(i.counterparty) : ''}</td><td>${esc(i.account_code)} ${esc(i.account_name)}</td>
      <td><span class="tag warn">${esc(i.status)}</span></td><td class="num">${fmt(i.amount)}</td></tr>`).join('')}
    </tbody><tfoot><tr><td colspan="6">已勾選 ${items.filter(i => SETTLE.checked.has(i.id)).length} 筆</td><td class="num"><b>${fmt(sum)}</b></td></tr></tfoot></table>`;
  const apply = () => {
    const s2 = items.filter(i => SETTLE.checked.has(i.id)).reduce((s, i) => s + i.amount, 0);
    if (MODE === 'pay') { $('#entryForm').amount.value = s2 || ''; updatePreview(false); }
    drawSettle();
  };
  $$('.st', box).forEach(c => c.onchange = () => { c.checked ? SETTLE.checked.add(+c.dataset.id) : SETTLE.checked.delete(+c.dataset.id); apply(); });
  $('#stAll').checked = items.every(i => SETTLE.checked.has(i.id));
  $('#stAll').onchange = e => { items.forEach(i => e.target.checked ? SETTLE.checked.add(i.id) : SETTLE.checked.delete(i.id)); apply(); };
}
function resetSettle() { SETTLE = { key: '', items: [], checked: new Set(), shown: false, timer: null }; drawSettle(); }

function updatePreview(withSettle = true) {
  if (withSettle) refreshSettle();
  const lines = buildLines();
  const adv = SETTINGS.acct_advance;
  const isAdv = adv && lines.some(l => l.credit && (l.account_code === adv || String(l.account_code).startsWith(adv + '-')));
  $('#cpLabel').textContent = isAdv ? '代墊人（列報人）' : '列報人／單位';
  $('#entryForm').counterparty.placeholder = isAdv ? '例：王小明、某某公司（誰先墊錢）' : '例：中華電信';
  const d = lines.reduce((s, l) => s + (l.debit || 0), 0), c = lines.reduce((s, l) => s + (l.credit || 0), 0);
  if (MODE === 'custom') {
    $('#sumD').textContent = fmt(d); $('#sumC').textContent = fmt(c);
    $('#sumMsg').innerHTML = Math.abs(d - c) < 0.005 ? (d ? '<span class="ok">✓ 借貸平衡</span>' : '') : `<span class="err">差額 ${fmt(d - c)}</span>`;
  }
  $('#preview').innerHTML = lines.length ? '<b>分錄預覽</b><table>' + lines.map(l =>
    `<tr><td>${l.debit ? '借' : '　　貸'}　${esc(l.account_code)} ${esc(acctName(l.account_code))}</td>
     <td class="num">${l.debit ? fmt(l.debit) : ''}</td><td class="num">${l.credit ? fmt(l.credit) : ''}</td></tr>`).join('') + '</table>'
    : '<span class="hint">輸入金額後會顯示借貸分錄預覽</span>';
}

// 「待處理」勾選框和款項狀態欄互相同步
function syncPendingChecks() {
  const s = $('#entryForm').status.value;
  $('#ckUnpaid').checked = isUnpaid(s); $('#ckSettle').checked = isToSettle(s);
}
function bindPendingChecks() {
  const f = $('#entryForm');
  f.status.addEventListener('input', syncPendingChecks);
  $('#ckUnpaid').onchange = e => { f.status.value = e.target.checked ? (MODE === 'income' ? '未收款' : '未付款') : ''; syncPendingChecks(); };
  $('#ckSettle').onchange = e => {
    const adv = buildLines().some(l => l.credit && l.account_code === SETTINGS.acct_advance);
    f.status.value = e.target.checked ? (adv ? '已代墊／返還待確認' : '付款／核銷待確認') : ''; syncPendingChecks();
  };
}

function resetForm(keepDate) {
  const f = $('#entryForm'), d = f.date.value;
  f.reset(); f.id.value = ''; f.quantity.value = 1;
  resetSettle();
  f.date.value = keepDate && d ? d : today();
  $('#lineRows').innerHTML = '';
  $('#btnSave').textContent = '儲存分錄（⌘/Ctrl+Enter）';
  setMode(MODE, MODE !== 'custom' ? { main: '' } : undefined);
  syncPendingChecks();
}

async function saveEntry(ev) {
  ev?.preventDefault();
  const f = $('#entryForm');
  const lines = buildLines();
  const bad = lines.find(l => !ACCT_BY[l.account_code]);
  if (bad) { $('#formMsg').innerHTML = `<span class="err">找不到會計科目：${esc(bad.account_code || '（空白）')}</span>`; return; }
  const body = {
    date: f.date.value, category: f.category.value, counterparty: f.counterparty.value, description: f.description.value,
    status: f.status.value, note: f.note.value, lines,
    unit_price: MODE !== 'custom' ? (calcVal(f.unit_price.value) || null) : null, quantity: MODE !== 'custom' ? (calcVal(f.quantity.value) || null) : null,
  };
  if (SETTLE.shown || f.id.value) body.settles = SETTLE.items.filter(i => SETTLE.checked.has(i.id)).map(i => i.id);
  if (body.settles?.length && !body.status) body.status = '已付款';
  try {
    if (f.id.value) await api('entries/' + f.id.value, { method: 'PUT', body });
    else await api('entries', { method: 'POST', body });
    toast(f.id.value ? '已更新分錄' : '已儲存分錄');
    $('#formMsg').innerHTML = '';
    if (MODE !== 'custom') {
      localStorage.setItem(`erp-last-${MODE}-main`, acctVal(f.main));
      localStorage.setItem(`erp-last-${MODE}-other`, acctVal(f.other));
    }
    lines.forEach(l => USAGE[l.account_code] = (USAGE[l.account_code] || 0) + 1);
    if (body.settles?.length) toast(`已儲存，並核銷 ${body.settles.length} 筆款項`);
    resetSettle();
    resetForm(true);
    (MODE === 'custom' ? $('#lineRows .lc') : f.main).focus();
    renderRecent();
  } catch (e) { $('#formMsg').innerHTML = `<span class="err">${esc(e.message)}</span>`; }
}

function editEntry(e) {
  showTab('entry');
  const f = $('#entryForm');
  resetSettle();
  setMode('custom');
  $('#lineRows').innerHTML = '';
  e.lines.forEach(addLine);
  ['id', 'date', 'category', 'counterparty', 'description', 'status', 'note'].forEach(k => f[k].value = e[k] ?? '');
  syncPendingChecks();
  $('#btnSave').textContent = `更新分錄 #${e.id}`;
  updatePreview();
  window.scrollTo(0, 0);
}

function entryRows(list, withActions = true) {
  const rows = [];
  list.forEach(e => {
    e.lines.forEach((l, i) => {
      rows.push(`<tr class="jentry ${i === 0 ? 'first' : ''}">
        <td>${i === 0 ? '#' + e.id : ''}</td><td class="nowrap">${i === 0 ? e.date : ''}</td>
        <td>${i === 0 ? `<b>${esc(e.description)}</b> ${e.counterparty ? '｜' + esc(e.counterparty) : ''}` : ''}</td>
        <td class="${l.credit ? 'cr' : ''}">${l.account_code} ${esc(l.account_name)}</td>
        <td class="num">${l.debit ? fmt(l.debit) : ''}</td><td class="num">${l.credit ? fmt(l.credit) : ''}</td>
        <td class="cs">${i === 0 ? `${e.category ? catTag(e.category) : ''}${stTag(e.status, e.settled_by)}` : ''}</td>
        <td>${i === 0 && withActions ? `<button class="ghost small" data-edit="${e.id}">編輯</button> <button class="danger small" data-del="${e.id}">刪除</button>` : ''}</td></tr>`);
    });
  });
  return table(['傳票', '日期', '摘要', '會計科目', '借方', '貸方', '分類／狀態', ''], rows, { num: [4, 5] });
}

function bindEntryActions(el, list) {
  $$('[data-edit]', el).forEach(b => b.onclick = () => editEntry(list.find(e => e.id == b.dataset.edit)));
  $$('[data-del]', el).forEach(b => b.onclick = async () => {
    if (!confirm(`確定刪除分錄 #${b.dataset.del}？`)) return;
    await api('entries/' + b.dataset.del, { method: 'DELETE' }); toast('已刪除'); refresh();
  });
}

async function renderRecent() {
  const list = (await api('entries')).slice(-10).reverse();
  $('#recent').innerHTML = entryRows(list);
  bindEntryActions($('#recent'), list);
  const cps = [...new Set((await api('entries')).map(e => e.counterparty).filter(Boolean))];
  $('#dlCounterparty').innerHTML = cps.map(c => `<option>${esc(c)}</option>`).join('');
}

async function renderJournal() {
  const list = await api(`entries?${period()}&q=${encodeURIComponent($('#jSearch').value)}`);
  const d = list.reduce((s, e) => s + e.amount, 0);
  $('#journal').innerHTML = `<p class="hint">共 ${list.length} 筆分錄，借貸合計 ${fmt(d)}</p>` + entryRows(list);
  bindEntryActions($('#journal'), list);
}

// ------------------------------------------------------------ 銀行
function fileToBase64(file) {
  return new Promise((ok, err) => {
    const r = new FileReader();
    r.onload = () => ok(r.result.split(',')[1]); r.onerror = err; r.readAsDataURL(file);
  });
}

async function importBank() {
  const file = $('#bankFile').files[0];
  if (!file) return toast('請先選擇檔案');
  try {
    const res = await api('bank/import', { method: 'POST', body: { filename: file.name, content: await fileToBase64(file), bank_account: $('#bankAcct').value } });
    $('#importMsg').innerHTML = `<span class="ok">匯入 ${res.added} 筆${res.skipped ? `，略過重複 ${res.skipped} 筆` : ''}。</span>`;
    $('#bankStatus').value = 'pending'; renderBank();
  } catch (e) { $('#importMsg').innerHTML = `<span class="err">${esc(e.message)}</span>`; }
}

async function renderBank() {
  const status = $('#bankStatus').value;
  const list = await api('bank/list?status=' + status);
  const rows = list.map(t => {
    const pending = !t.entry_id && !t.ignored;
    return `<tr data-id="${t.id}">
      <td><input type="checkbox" class="bk" ${pending ? '' : ''}></td><td>${t.date}</td><td>${esc(t.description)}</td>
      <td class="num">${t.amount < 0 ? fmt(-t.amount) : ''}</td><td class="num">${t.amount > 0 ? fmt(t.amount) : ''}</td>
      <td class="num">${fmt(t.balance)}</td>
      <td>${pending ? `<input class="ba" data-sug="${esc(t.suggested || '')}" data-out="${t.amount < 0 ? 1 : 0}" data-bank="${esc(t.bank_account)}">` : (t.entry_id ? `<span class="tag in">已入帳 #${t.entry_id}</span>` : '<span class="tag">已忽略</span>')}</td>
      <td>${pending ? `<input class="bc" list="dlCategory" style="width:110px" placeholder="分類">` : ''}</td>
      <td>${pending ? `<input class="bp" list="dlCounterparty" style="width:120px" placeholder="對象">` : ''}</td></tr>`;
  });
  $('#bankList').innerHTML = table(['<input type="checkbox" id="bkAll">', '日期', '摘要', '支出', '存入', '餘額', '對應科目', '款項分類', '列報人／單位'], rows, { num: [3, 4, 5] });
  $$('#bankList input.ba').forEach(i => {
    const out = i.dataset.out === '1', bank = i.dataset.bank;
    acctInput(i, { value: i.dataset.sug, filter: a => a.code !== bank && (out ? ['expense', 'liability', 'asset'] : ['revenue', 'liability', 'equity', 'asset']).includes(a.type) });
    i.addEventListener('acctchange', () => { const c = $('.bk', i.closest('tr')); if (c) c.checked = true; });
  });
  $('#bkAll')?.addEventListener('change', e => $$('.bk').forEach(c => c.checked = e.target.checked));
  $$('#bankList tbody tr[data-id]').forEach(tr => $$('select,input:not(.bk)', tr).forEach(i => i.addEventListener('change', () => $('.bk', tr).checked = true)));
}

const checkedBank = () => $$('#bankList tbody tr[data-id]').filter(tr => $('.bk', tr)?.checked);

async function bookBank() {
  const items = checkedBank().filter(tr => $('.ba', tr)).map(tr => ({
    id: +tr.dataset.id, account_code: acctVal($('.ba', tr)), category: $('.bc', tr).value, counterparty: $('.bp', tr).value }));
  if (!items.length) return toast('請勾選待處理的交易');
  if (items.some(i => !i.account_code)) return toast('有勾選的交易還沒填對應科目');
  const r = await api('bank/book', { method: 'POST', body: { items } });
  toast(`已建立 ${r.created} 筆分錄`); renderBank();
}

// ------------------------------------------------------------ 報表
function reportHeader(r, sub) {
  return `<h2>${esc(SETTINGS.company_name || '')}　${r.title}</h2><div class="subtitle">${sub}　單位：${esc(SETTINGS.currency || '新臺幣元')}</div>`;
}
const periodText = r => r.start || r.end ? `${r.start || '開帳'} ～ ${r.end || '今日'}` : '全部期間';
function groupRows(groups) {
  const out = [];
  groups.forEach(g => {
    out.push(`<tr class="group"><td colspan="2">${esc(g.name)}</td></tr>`);
    g.items.forEach(i => out.push(`<tr><td class="indent">${i.code} ${esc(i.name)}</td><td class="num">${money(i.amount)}</td></tr>`));
    out.push(`<tr class="total"><td>${esc(g.name)}合計</td><td class="num">${money(g.total)}</td></tr>`);
  });
  return out;
}

async function renderReport() {
  const r = await api(`reports/${REPORT}?${period()}`);
  let html = '';
  if (REPORT === 'balance') {
    html = reportHeader(r, `截至 ${r.as_of || '今日'}`) +
      table(['資產', '金額'], [...groupRows(r.assets), `<tr class="grand"><td>資產總計</td><td class="num">${fmt(r.total_assets)}</td></tr>`], { num: [1] }) + '<br>' +
      table(['負債及權益', '金額'], [...groupRows(r.liabilities), `<tr class="total"><td>負債總計</td><td class="num">${fmt(r.total_liabilities)}</td></tr>`,
        ...groupRows(r.equity), `<tr class="total"><td>權益總計</td><td class="num">${money(r.total_equity)}</td></tr>`,
        `<tr class="grand"><td>負債及權益總計</td><td class="num">${fmt(r.total_liabilities + r.total_equity)}</td></tr>`], { num: [1] }) +
      (r.balanced ? '<p class="ok">✓ 資產 ＝ 負債 ＋ 權益</p>' : '<p class="err">⚠ 資產負債不平衡，請檢查分錄</p>');
  } else if (REPORT === 'income') {
    html = reportHeader(r, periodText(r)) +
      table(['收入', '金額'], [...groupRows(r.revenue), `<tr class="total"><td>收入合計</td><td class="num">${fmt(r.total_revenue)}</td></tr>`], { num: [1] }) + '<br>' +
      table(['成本及費用', '金額'], [...groupRows(r.expense), `<tr class="total"><td>成本及費用合計</td><td class="num">${fmt(r.total_expense)}</td></tr>`,
        `<tr><td>營業毛利</td><td class="num">${money(r.gross_profit)}</td></tr>`,
        `<tr><td>營業淨利（損）</td><td class="num">${money(r.operating_income)}</td></tr>`,
        `<tr class="grand"><td>本期淨利（損）</td><td class="num">${fmt(r.net_income)}</td></tr>`], { num: [1] });
  } else if (REPORT === 'cashflow') {
    const rows = [];
    r.sections.forEach(s => {
      rows.push(`<tr class="group"><td colspan="2">${s.name}</td></tr>`);
      s.items.forEach(i => rows.push(`<tr><td class="indent">${esc(i.name)}</td><td class="num">${money(i.amount)}</td></tr>`));
      rows.push(`<tr class="total"><td>${s.name}淨額</td><td class="num">${money(s.total)}</td></tr>`);
    });
    rows.push(`<tr class="total"><td>本期現金淨增（減）</td><td class="num">${money(r.net_change)}</td></tr>`,
      `<tr><td>期初現金及約當現金</td><td class="num">${money(r.begin_cash)}</td></tr>`,
      `<tr class="grand"><td>期末現金及約當現金</td><td class="num">${fmt(r.end_cash)}</td></tr>`);
    html = reportHeader(r, periodText(r)) + table(['項目', '金額'], rows, { num: [1] }) +
      (r.check ? '' : '<p class="err">⚠ 期初＋淨變動 ≠ 期末，請檢查是否有缺漏分錄</p>');
  } else if (REPORT === 'equity') {
    const head = ['項目', ...r.columns.map(c => esc(c.name)), '權益合計'];
    const rows = r.rows.map((row, i) => `<tr class="${i === r.rows.length - 1 ? 'grand' : ''}"><td>${row.name}</td>${r.columns.map(c => `<td class="num">${money(row.values[c.key])}</td>`).join('')}<td class="num">${money(row.total)}</td></tr>`);
    html = reportHeader(r, periodText(r)) + table(head, rows, { num: head.map((_, i) => i).slice(1) });
  }
  $('#report').innerHTML = html;
}

// ------------------------------------------------------------ 科目餘額表、明細分類帳
let TB = null;
async function renderTrial() {
  TB = await api(`reports/trial?${period()}&level=${$('#tbLevel').value}&zero=${$('#tbZero').checked ? 1 : 0}`);
  drawTrial();
}
function drawTrial() {
  const r = TB, q = $('#tbFilter').value.trim().toLowerCase();
  const n = v => v ? fmt(v) : '';
  const cells = x => ['open_d', 'open_c', 'd', 'c', 'end_d', 'end_c'].map(k => `<td class="num">${n(x[k])}</td>`).join('');
  const rows = [];
  r.groups.forEach(g => {
    const items = g.rows.filter(x => !q || x.code.toLowerCase().includes(q) || x.name.toLowerCase().includes(q));
    if (!items.length) return;
    rows.push(`<tr class="group"><td colspan="8">${esc(g.name)}</td></tr>`);
    items.forEach(x => rows.push(`<tr class="tb-${x.kind}" data-code="${esc(x.code)}"><td>${esc(x.code)}</td><td class="${x.kind === 'child' ? 'indent' : ''}">${esc(x.name)}</td>${cells(x)}</tr>`));
    if (!q) rows.push(`<tr class="total"><td></td><td>${esc(g.total.name)}</td>${cells(g.total)}</tr>`);
  });
  if (!q) rows.push(`<tr class="grand"><td></td><td>總計</td>${cells(r.grand)}</tr>`);
  const ok = r.balanced.open && r.balanced.period && r.balanced.end;
  $('#trial').innerHTML = reportHeader(r, periodText(r)) +
    `<table class="tb"><thead><tr><th rowspan="2">代號</th><th rowspan="2">科目名稱</th><th colspan="2" class="c">期初餘額</th><th colspan="2" class="c">本期發生額</th><th colspan="2" class="c">期末餘額</th></tr>
     <tr><th class="num">借方</th><th class="num">貸方</th><th class="num">借方</th><th class="num">貸方</th><th class="num">借方</th><th class="num">貸方</th></tr></thead>
     <tbody>${rows.join('') || '<tr><td colspan="8" class="hint">沒有資料</td></tr>'}</tbody></table>` +
    (ok ? '<p class="ok">✓ 期初、本期、期末借貸皆平衡</p>' : '<p class="err">⚠ 借貸不平衡，請檢查分錄</p>') +
    (r.note ? `<p class="hint">${esc(r.note)}</p>` : '');
  $$('#trial tr[data-code]').forEach(tr => tr.onclick = () => showLedger(tr.dataset.code));
}
async function showLedger(code) {
  if (!code) return;
  const r = await api(`reports/ledger?code=${encodeURIComponent(code)}&${period()}`);
  const rows = [`<tr class="total"><td colspan="4">期初餘額</td><td></td><td></td><td class="num">${money(r.opening)}</td></tr>`];
  r.rows.forEach(x => rows.push(`<tr><td>${x.date}</td><td>#${x.id}</td><td>${esc(x.description)}${x.counterparty ? '｜' + esc(x.counterparty) : ''}${x.account_code !== code ? `<br><small class="hint">${esc(x.account_code)} ${esc(x.account_name)}</small>` : ''}${x.memo ? `<br><small class="hint">${esc(x.memo)}</small>` : ''}</td>
    <td><small>${esc(x.contra)}</small></td><td class="num">${x.debit ? fmt(x.debit) : ''}</td><td class="num">${x.credit ? fmt(x.credit) : ''}</td><td class="num">${money(x.balance)}</td></tr>`));
  rows.push(`<tr class="grand"><td colspan="4">本期合計／期末餘額</td><td class="num">${fmt(r.total_d)}</td><td class="num">${fmt(r.total_c)}</td><td class="num">${fmt(r.closing)}</td></tr>`);
  $('#modalBody').innerHTML = `<h2>${esc(r.code)} ${esc(r.name)}　明細分類帳</h2><div class="subtitle">${periodText(r)}　餘額以「借方為正、貸方為負」表示</div>` +
    table(['日期', '傳票', '摘要', '對方科目', '借方', '貸方', '餘額'], rows, { num: [4, 5, 6] });
  $('#modal').hidden = false;
}

// ------------------------------------------------------------ 科目、設定
function renderAccounts() {
  const q = $('#acctSearch').value.trim().toLowerCase(), all = $('#acctShowInactive').checked;
  const list = ACCTS.filter(a => (all || a.active) && (!q || a.code.toLowerCase().startsWith(q) || a.name.toLowerCase().includes(q)));
  $('#acctCount').textContent = `共 ${list.length} 個科目`;
  $('#acctList').innerHTML = table(['代號', '名稱', '類別', '子分類', '現金流量', '關鍵字', '啟用'],
    list.slice(0, 400).map(a => `<tr data-code="${esc(a.code)}" style="cursor:pointer" class="${a.has_children ? 'b' : ''}"><td>${esc(a.code)}</td><td class="${a.parent ? 'indent' : ''}">${esc(a.name)}</td><td>${TYPE[a.type]}</td>
      <td>${esc(a.subtype)}</td><td>${CF[a.cf] || a.cf}</td><td>${esc(a.keywords)}</td><td>${a.active ? '✓' : '—'}</td></tr>`)
      .concat(list.length > 400 ? [`<tr><td colspan="7" class="hint">只顯示前 400 個，請用搜尋縮小範圍</td></tr>`] : []));
  $$('#acctList tr[data-code]').forEach(tr => tr.onclick = () => {
    const a = ACCT_BY[tr.dataset.code], f = $('#acctForm');
    Object.keys(a).forEach(k => f[k] && (f[k].value = a[k]));
    window.scrollTo(0, 0);
  });
}
function renderSettings() {
  const f = $('#setForm');
  Object.entries(SETTINGS).forEach(([k, v]) => f[k] && (f[k].value = v));
  $$('.acct-setting', f).forEach(i => acctInput(i, { value: SETTINGS[i.name] || '' }));
  $$('input, select', f).forEach(i => i.disabled = !ME || ME.role !== 'admin');
  if (ME && ME.role === 'admin') { renderSync(); renderUsers(); }
}
async function renderUsers(data) {
  const { users, roles } = data || await api('users');
  $('#userList').innerHTML = table(['帳號', '顯示名稱', '角色', '狀態', '最後登入', ''],
    users.map(u => `<tr data-uid="${u.id}" class="${u.active ? '' : 'user-off'}"><td>${esc(u.username)}${ME && u.id === ME.id ? '（你）' : ''}</td>
      <td>${esc(u.display_name)}</td>
      <td><select class="uRole">${Object.entries(roles).map(([k, v]) => `<option value="${k}" ${k === u.role ? 'selected' : ''}>${v}</option>`).join('')}</select></td>
      <td>${u.active ? '啟用' : '停用'}</td><td>${esc((u.last_login || '').slice(0, 16))}</td>
      <td><button class="ghost small uPw">重設密碼</button> <button class="ghost small uAct">${u.active ? '停用' : '啟用'}</button></td></tr>`));
  const put = async (id, body, msg) => {
    try { await renderUsers(await api('users/' + id, { method: 'PUT', body })); toast(msg); }
    catch (e) { toast(e.message); renderUsers(); }
  };
  $$('#userList tr[data-uid]').forEach(tr => {
    const id = tr.dataset.uid, u = users.find(x => String(x.id) === id);
    $('.uRole', tr).onchange = e => put(id, { role: e.target.value }, '角色已修改');
    $('.uAct', tr).onclick = () => put(id, { active: u.active ? 0 : 1 }, u.active ? '已停用' : '已啟用');
    $('.uPw', tr).onclick = () => {
      const pw = prompt(`幫 ${u.username} 設定新密碼（至少 8 個字元）：`);
      if (pw) put(id, { password: pw }, '密碼已重設，請把新密碼告訴對方');
    };
  });
}
function renderSync() {
  const s = SYNC;
  $('#syncRole').value = s.role || 'off';
  $('#syncDir').value = s.cloud_dir || '';
  $('#syncDevice').value = s.device_name || '';
  $('#dlCloud').innerHTML = (s.candidates || []).map(c => `<option value="${esc(c)}">`).join('');
  const c = s.cloud;
  $('#syncStatus').innerHTML = [
    `這台電腦：${esc(s.device_name || s.host)}`,
    c ? `雲端第 ${esc(c.rev || '?')} 版：${esc((c.updated_at || '').replace('T', ' '))}（${esc(c.host)}${c.user ? '，' + esc(c.user) : ''} 上傳）` : (s.role !== 'off' ? '雲端資料夾裡還沒有資料' : ''),
    s.last_sync ? `這台上次同步：${esc(s.last_sync.replace('T', ' '))}` : '',
    s.dirty ? '有修改等待上傳（停止修改 30 秒後自動上傳）' : '',
    (s.others || []).length ? '正在使用中的其他電腦：' + s.others.map(o => `${esc(o.device_name)}（${esc(o.user || '')}）`).join('、') : '',
    !s.cloud_dir && !(s.candidates || []).length ? '這台電腦還沒找到雲端硬碟資料夾（請先安裝並登入 Google Drive 電腦版等）' : '',
    s.message ? esc(s.message) : '',
  ].filter(Boolean).join('<br>');
  $('#btnSyncPush').disabled = s.role !== 'editor';
  $('#btnSyncPull').disabled = !s.cloud;
}

// ------------------------------------------------------------ 事件（登入成功後由 gate.js 呼叫）
async function showUpdateNotes() {
  const v = await api('version').catch(() => null);
  if (!v) return;
  $$('.appVersion').forEach(el => el.textContent = v.version);
  if (!v.message || localStorage.getItem('erp-update-seen') === v.version + v.message) return;
  localStorage.setItem('erp-update-seen', v.version + v.message);
  $('#modalBody').innerHTML = `<h3>${esc(v.message)}</h3>
    ${v.notes ? `<div class="notes">${esc(v.notes)}</div>` : ''}
    <p class="hint">資料和設定都沒有變動。舊版程式備份在 <code>versions/</code> 資料夾。</p>`;
  $('#modal').hidden = false;
}

async function startApp() {
  await loadMeta();
  showUpdateNotes();
  const saved = JSON.parse(localStorage.getItem('erp-range') || 'null');
  if (saved) { $('#pStart').value = saved[0]; $('#pEnd').value = saved[1]; }
  else { const y = new Date().getFullYear(); $('#pStart').value = `${y}-01-01`; $('#pEnd').value = `${y}-12-31`; }

  bindPendingChecks();
  $$('.tabs button').forEach(b => b.onclick = () => showTab(b.dataset.tab));
  $$('[data-range]').forEach(b => b.onclick = () => setRange(b.dataset.range));
  ['#pStart', '#pEnd'].forEach(s => $(s).addEventListener('change', () => {
    localStorage.setItem('erp-range', JSON.stringify([$('#pStart').value, $('#pEnd').value])); refresh(); }));
  $('#btnExport').onclick = () => { location.href = '/api/export?' + period(); };

  $$('#modes button').forEach(b => b.onclick = () => setMode(b.dataset.mode));
  const f = $('#entryForm');
  f.onsubmit = saveEntry;
  f.addEventListener('keydown', e => {
    if (e.key !== 'Enter' || e.isComposing || e.keyCode === 229) return;
    if (e.ctrlKey || e.metaKey) return saveEntry(e);
    if (e.target.matches('button')) return;
    if (e.target.matches('input, select')) { e.preventDefault(); focusNext(e.target); }
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !$('#modal').hidden) { $('#modal').hidden = true; return; }
    if (e.altKey && /^Digit[1-4]$/.test(e.code) && current() === 'entry') {
      e.preventDefault(); setMode(['expense', 'income', 'pay', 'custom'][+e.code.slice(5) - 1]);
      (MODE === 'custom' ? $('#lineRows .lc') : f.main)?.focus();
    }
  });
  f.amount.addEventListener('input', updatePreview);
  f.addEventListener('acctchange', updatePreview);
  const calc = () => { const p = calcVal(f.unit_price.value), q = calcVal(f.quantity.value) || 1; if (p) { f.amount.value = Math.round(p * q * 100) / 100; updatePreview(); } };
  f.unit_price.addEventListener('input', calc); f.quantity.addEventListener('input', calc);
  bindCalc(f.amount, updatePreview); bindCalc(f.unit_price, calc); bindCalc(f.quantity, calc);
  f.other.addEventListener('acctchange', () => {
    const a = ACCT_BY[acctVal(f.other)];
    if (MODE === 'expense' && a && !f.status.value) { f.status.value = a.type === 'liability' ? (a.code === SETTINGS.acct_advance ? '已代墊／返還待確認' : '未付款') : '已付款'; syncPendingChecks(); }
  });
  $('#addLine').onclick = () => addLine();
  $('#btnReset').onclick = () => resetForm();
  f.date.value = today();
  setMode('expense');

  $('#jSearch').addEventListener('input', () => renderJournal());
  $('#tbLevel').onchange = renderTrial; $('#tbZero').onchange = renderTrial;
  $('#tbFilter').addEventListener('input', () => TB && drawTrial());
  $('#btnTbExport').onclick = () => { location.href = `/api/export/trial?${period()}&level=${$('#tbLevel').value}`; };
  $('#modalClose').onclick = () => $('#modal').hidden = true;
  $('#modal').onclick = e => { if (e.target.id === 'modal') $('#modal').hidden = true; };
  $('#acctSearch').addEventListener('input', renderAccounts);
  $('#acctShowInactive').onchange = renderAccounts;
  $('#btnChartImport').onclick = async () => {
    const file = $('#chartFile').files[0];
    if (!file) return toast('請先選擇檔案');
    try {
      const r = await api('accounts/import', { method: 'POST', body: { filename: file.name, content: await fileToBase64(file), deactivate_missing: $('#chartDeactivate').checked } });
      $('#chartMsg').innerHTML = `<span class="ok">讀到 ${r.total} 個科目：新增 ${r.added}、更新 ${r.updated}${r.deactivated ? `、停用 ${r.deactivated}` : ''}。</span>`;
      await loadMeta(); renderAccounts();
    } catch (e) { $('#chartMsg').innerHTML = `<span class="err">${esc(e.message)}</span>`; }
  };
  $('#btnSyncSave').onclick = async () => {
    const btn = $('#btnSyncSave'); btn.disabled = true;
    try {
      SYNC = await api('sync/config', { method: 'POST', body: { role: $('#syncRole').value, cloud_dir: $('#syncDir').value, device_name: $('#syncDevice').value } });
      toast(SYNC.message || '同步設定已儲存');
      if ((SYNC.conflicts || []).length) showConflicts();
      await loadMeta(); refresh();
    } catch (e) { toast(e.message); }
    finally { btn.disabled = false; }
  };
  $('#btnSyncPush').onclick = () => { if (confirm('用這台電腦的資料覆蓋雲端？雲端原本那份會先備份到這台電腦的 data/backups/。')) syncNow(null, 'push'); };
  $('#btnSyncPull').onclick = () => { if (confirm('用雲端的資料覆蓋這台電腦？（覆蓋前會自動備份）')) syncNow(null, 'pull'); };
  $('#btnSyncNow').onclick = () => syncNow();
  $('#btnQuit').onclick = quitApp;
  setInterval(async () => {
    try {
      const s = await api('sync/status');
      const reload = s.data_rev !== SYNC.data_rev;
      s._shownStartup = true; SYNC = s; renderBanner();
      if (reload) { toast(s.message || '已載入別台電腦的修改'); await loadMeta(); refresh(); }
      if (current() === 'settings' && ME && ME.role === 'admin') renderSync();
    } catch {}
  }, 15000);
  $('#btnImport').onclick = importBank;
  $('#bankStatus').onchange = renderBank;
  $('#btnBook').onclick = bookBank;
  $('#btnIgnore').onclick = async () => { const ids = checkedBank().map(tr => +tr.dataset.id); if (!ids.length) return; await api('bank/ignore', { method: 'POST', body: { ids } }); renderBank(); };
  $('#btnBankDel').onclick = async () => { const ids = checkedBank().map(tr => +tr.dataset.id); if (!ids.length || !confirm(`刪除 ${ids.length} 筆未入帳的銀行明細？`)) return; await api('bank/delete', { method: 'POST', body: { ids } }); renderBank(); };

  $$('#reportTabs button').forEach(b => b.onclick = () => { REPORT = b.dataset.r; $$('#reportTabs button').forEach(x => x.classList.toggle('active', x === b)); renderReport(); });

  $('#acctForm').onsubmit = async e => {
    e.preventDefault();
    try { await api('accounts', { method: 'POST', body: Object.fromEntries(new FormData(e.target)) }); await loadMeta(); renderAccounts(); e.target.reset(); toast('科目已儲存'); setMode(MODE); }
    catch (err) { toast(err.message); }
  };
  $('#setForm').onsubmit = async e => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(e.target));
    const bad = $$('.acct-setting', e.target).find(i => !ACCT_BY[i.value]);
    if (bad) return $('#setMsg').innerHTML = `<span class="err">找不到科目：${esc(bad.value)}</span>`;
    try { await api('settings', { method: 'PUT', body }); await loadMeta(); $('#setMsg').innerHTML = '<span class="ok">已儲存</span>'; }
    catch (err) { $('#setMsg').innerHTML = `<span class="err">${esc(err.message)}</span>`; }
  };
  $('#setForm').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.target.matches('.acct-in')) e.preventDefault(); });

  $('#btnReportImport').onclick = async () => {
    const file = $('#reportFile').files[0];
    if (!file) return toast('請先選擇檔案');
    try {
      const r = await api('import-report', { method: 'POST', body: { filename: file.name, content: await fileToBase64(file) } });
      $('#reportMsg').innerHTML = `<span class="ok">已從「${esc(r.sheet)}」建立 ${r.created} 筆分錄。</span>`;
    } catch (e) { $('#reportMsg').innerHTML = `<span class="err" style="white-space:pre-line">${esc(e.message)}</span>`; }
  };

  $('#userForm').onsubmit = async e => {
    e.preventDefault();
    try {
      await renderUsers(await api('users', { method: 'POST', body: Object.fromEntries(new FormData(e.target)) }));
      e.target.reset(); $('#userMsg').innerHTML = '<span class="ok">已新增</span>';
    } catch (err) { $('#userMsg').innerHTML = `<span class="err">${esc(err.message)}</span>`; }
  };

  window.addEventListener('hashchange', () => { if (!$('#tab-' + current())?.classList.contains('active')) showTab(current()); });
  showTab(current());
}
