// 登入畫面與第一次啟動精靈。通過之後才呼叫 app.js 的 startApp()。
let ME = null, APP_STARTED = false;

const gate = {
  el: () => document.getElementById('gate'),
  body: () => document.getElementById('gateBody'),
  show(html) { this.body().innerHTML = html; this.el().hidden = false; document.body.classList.add('gated'); },
  hide() { this.el().hidden = true; document.body.classList.remove('gated'); },
};
const gEsc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

async function gApi(path, body) {
  const res = await fetch('/api/' + path, {
    method: body ? 'POST' : 'GET', headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}
function gFile(file) {
  return new Promise((ok, bad) => { const r = new FileReader(); r.onload = () => ok(r.result.split(',')[1]); r.onerror = bad; r.readAsDataURL(file); });
}
function gForm(id, handler) {
  const f = document.getElementById(id);
  f.onsubmit = async e => {
    e.preventDefault();
    const msg = f.querySelector('.gmsg'), btn = f.querySelector('button[type=submit]');
    msg.textContent = ''; btn.disabled = true;
    try { await handler(Object.fromEntries(new FormData(f)), f); }
    catch (err) { msg.textContent = err.message; }
    finally { btn.disabled = false; }
  };
  f.querySelector('input:not([type=hidden]):not([type=radio])')?.focus();
}

async function gateCheck() {
  const s = await gApi('auth/status');
  if (s.state === 'new') return showWelcome();
  if (s.state === 'upgrade') return showUpgrade();
  if (!s.user) return showLogin(s);
  return enterApp(s.user);
}

function enterApp(user) {
  ME = user;
  gate.hide();
  document.body.classList.remove('role-admin', 'role-accountant', 'role-viewer');
  document.body.classList.add('role-' + user.role);
  document.getElementById('meName').textContent = `${user.display_name || user.username}（${user.role_name}）`;
  if (!APP_STARTED) { APP_STARTED = true; startApp(); }
  else { loadMeta().then(refresh); }
}

// ------------------------------------------------------------ 登入
function showLogin(s = {}) {
  gate.show(`
    <h2>${gEsc(s.company_name || '台灣小公司財務 ERP')}</h2>
    ${s.tax_id ? `<p class="hint">統一編號 ${gEsc(s.tax_id)}</p>` : ''}
    <form id="fLogin" autocomplete="on">
      <label>帳號<input name="username" autocomplete="username" required></label>
      <label>密碼<input name="password" type="password" autocomplete="current-password" required></label>
      <p class="gmsg err"></p>
      <button type="submit" class="primary">登入</button>
    </form>
    <p class="hint">忘記密碼：請其他管理員在「設定 → 使用者」重設；只有一個管理員時，在程式資料夾執行 <code>python3 run.py --reset-password 帳號</code>。</p>
    <p class="hint ver">版本 ${gEsc(s.version || '')}</p>`);
  gForm('fLogin', async b => { const r = await gApi('auth/login', b); enterApp(r.user); });
}

// ------------------------------------------------------------ 精靈：第一頁
function showWelcome() {
  gate.show(`
    <h2>歡迎使用台灣小公司財務 ERP</h2>
    <p>第一次使用，請選擇要怎麼開始：</p>
    <div class="gchoices">
      <button class="gchoice" data-go="create"><b>建立新公司</b><span>輸入公司名稱、統一編號，建立管理員帳號，選一份科目表。</span></button>
      <button class="gchoice" data-go="join"><b>加入既有公司</b><span>公司已經在別台電腦用了，從共用的雲端硬碟資料夾下載資料。</span></button>
      <button class="gchoice" data-go="restore"><b>從備份檔還原</b><span>有之前備份的 <code>erp.db</code> 檔案。</span></button>
    </div>`);
  document.querySelectorAll('[data-go]').forEach(b => b.onclick = () => ({ create: showCreate, join: showJoin, restore: showRestore })[b.dataset.go]());
}
const backBtn = '<button type="button" class="ghost" onclick="showWelcome()">← 上一步</button>';

const companyFields = (st = {}) => `
  <fieldset><legend>公司資料</legend>
    <div class="row">
      <label class="grow">公司名稱 *<input name="company_name" value="${gEsc(st.company_name || '')}" required placeholder="報表和 Excel 的抬頭會用這個名稱"></label>
      <label>統一編號<input name="tax_id" value="${gEsc(st.tax_id || '')}" inputmode="numeric" maxlength="8" placeholder="8 位數字，可之後再填"></label>
    </div>
    <div class="row">
      <label>負責人<input name="owner_name" value="${gEsc(st.owner_name || '')}"></label>
      <label>會計年度起始月<select name="fiscal_start_month">${Array.from({ length: 12 }, (_, i) => `<option value="${i + 1}" ${String(i + 1) === String(st.fiscal_start_month || 1) ? 'selected' : ''}>${i + 1} 月</option>`).join('')}</select></label>
    </div>
  </fieldset>
  <fieldset><legend>管理員帳號</legend>
    <div class="row">
      <label>帳號 *<input name="username" autocomplete="username" required placeholder="英文或數字，例如 admin"></label>
      <label>顯示名稱<input name="display_name" placeholder="例如：會計 小王"></label>
    </div>
    <div class="row">
      <label>密碼 *<input name="password" type="password" autocomplete="new-password" required minlength="8" placeholder="至少 8 個字元"></label>
      <label>再輸入一次 *<input name="password2" type="password" autocomplete="new-password" required minlength="8"></label>
    </div>
    <p class="hint">管理員可以新增其他使用者（記帳、唯讀）。密碼加密後才儲存，請自己記好。</p>
  </fieldset>`;

// ------------------------------------------------------------ 建立新公司
async function showCreate() {
  const s = await gApi('setup/status');
  gate.show(`
    <h2>建立新公司</h2>
    <form id="fCreate">
      ${companyFields()}
      <fieldset><legend>會計科目表</legend>
        ${Object.entries(s.charts).map(([k, v], i) => `<label class="radio"><input type="radio" name="chart" value="${k}" ${i === 0 ? 'checked' : ''}> ${gEsc(v)}</label>`).join('')}
        <label class="radio"><input type="radio" name="chart" value="file"> 匯入自己的科目表（Excel 或 CSV，要有「科目代號」「科目名稱」兩欄）</label>
        <input type="file" id="gChartFile" accept=".xlsx,.xlsm,.csv" hidden>
        <p class="hint">之後都可以在「會計科目」頁新增、修改、停用，或再匯入。</p>
      </fieldset>
      <p class="hint">雲端同步（讓別台電腦一起用）可以建立完成後，在「設定」裡開啟。</p>
      <p class="gmsg err"></p>
      <div class="row">${backBtn}<button type="submit" class="primary">建立公司</button></div>
    </form>`);
  const fileIn = document.getElementById('gChartFile');
  document.querySelectorAll('[name=chart]').forEach(r => r.onchange = () => { fileIn.hidden = r.value !== 'file' || !r.checked; });
  gForm('fCreate', async b => {
    if (b.password !== b.password2) throw new Error('兩次輸入的密碼不一樣');
    if (b.chart === 'file') {
      const file = fileIn.files[0];
      if (!file) throw new Error('請選擇科目表檔案');
      b.chart_file = { filename: file.name, content: await gFile(file) };
    }
    await gApi('setup/create', b);
    const r = await gApi('auth/login', { username: b.username, password: b.password });
    enterApp(r.user);
  });
}

// ------------------------------------------------------------ 舊版資料升級
async function showUpgrade() {
  const s = await gApi('setup/status');
  gate.show(`
    <h2>升級到有帳號的新版本</h2>
    <p>找到這台電腦原本的資料：<b>${s.counts.accounts}</b> 個會計科目、<b>${s.counts.entries}</b> 筆傳票。全部會保留，升級前已自動備份。</p>
    <p>只要補上公司資料、建立管理員帳號就可以繼續使用。</p>
    <form id="fUpgrade">
      ${companyFields(s.settings)}
      <p class="gmsg err"></p>
      <button type="submit" class="primary">完成升級</button>
    </form>`);
  gForm('fUpgrade', async b => {
    if (b.password !== b.password2) throw new Error('兩次輸入的密碼不一樣');
    await gApi('setup/upgrade', b);
    const r = await gApi('auth/login', { username: b.username, password: b.password });
    enterApp(r.user);
  });
}

// ------------------------------------------------------------ 加入既有公司
async function showJoin() {
  const s = await gApi('setup/status');
  gate.show(`
    <h2>加入既有公司</h2>
    <ol class="hint">
      <li>這台電腦先安裝並登入雲端硬碟（例如 Google Drive 電腦版），等第一台電腦共用給你的資料夾出現。</li>
      <li>在下面選那個資料夾，程式會下載公司資料。</li>
      <li>用管理員幫你開的帳號登入。</li>
    </ol>
    <form id="fJoin">
      <label>雲端資料夾路徑 *<input name="cloud_dir" list="gCloud" required placeholder="例：/Users/你/Library/CloudStorage/GoogleDrive-…/我的雲端硬碟/公司ERP"></label>
      <datalist id="gCloud">${s.candidates.map(c => `<option value="${gEsc(c)}">`).join('')}</datalist>
      ${s.candidates.length ? '' : '<p class="hint">這台電腦還沒找到雲端硬碟資料夾，請先安裝雲端硬碟程式。</p>'}
      <label>這台電腦的角色<select name="role"><option value="editor">可以記帳（自動上傳和下載）</option><option value="viewer">只看資料（唯讀，自動下載）</option></select></label>
      <p class="gmsg err"></p>
      <div class="row">${backBtn}<button type="submit" class="primary">下載公司資料</button></div>
    </form>`);
  gForm('fJoin', async b => {
    const r = await gApi('setup/join', b);
    if (r.state === 'upgrade') return showUpgrade();
    showLogin(await gApi('auth/status'));
  });
}

// ------------------------------------------------------------ 從備份還原
function showRestore() {
  gate.show(`
    <h2>從備份檔還原</h2>
    <form id="fRestore">
      <label>選擇備份檔（.db）<input type="file" id="gDbFile" accept=".db,.sqlite" required></label>
      <p class="hint">備份檔通常在程式資料夾的 <code>data/</code> 或 <code>data/backups/</code> 裡。</p>
      <p class="gmsg err"></p>
      <div class="row">${backBtn}<button type="submit" class="primary">還原</button></div>
    </form>`);
  gForm('fRestore', async () => {
    const file = document.getElementById('gDbFile').files[0];
    if (!file) throw new Error('請選擇備份檔');
    const r = await gApi('setup/restore', { filename: file.name, content: await gFile(file) });
    if (r.state === 'upgrade') return showUpgrade();
    if (r.state === 'new') throw new Error('備份檔裡沒有資料');
    showLogin(await gApi('auth/status'));
  });
}

// ------------------------------------------------------------ 登出、修改密碼
async function logout() {
  await fetch('/api/auth/logout', { method: 'POST' });
  ME = null;
  showLogin(await gApi('auth/status'));
}
function changePassword() {
  gate.show(`
    <h2>修改密碼</h2>
    <form id="fPw">
      <label>目前的密碼<input name="old" type="password" autocomplete="current-password" required></label>
      <label>新密碼<input name="new" type="password" autocomplete="new-password" required minlength="8"></label>
      <label>再輸入一次<input name="new2" type="password" autocomplete="new-password" required minlength="8"></label>
      <p class="gmsg err"></p>
      <div class="row"><button type="button" class="ghost" id="gPwCancel">取消</button><button type="submit" class="primary">儲存</button></div>
    </form>`);
  document.getElementById('gPwCancel').onclick = () => gate.hide();
  gForm('fPw', async b => {
    if (b.new !== b.new2) throw new Error('兩次輸入的新密碼不一樣');
    await gApi('auth/password', { old: b.old, new: b.new });
    gate.hide(); toast('密碼已修改');
  });
}

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('btnLogout').onclick = logout;
  document.getElementById('btnPassword').onclick = changePassword;
  gateCheck().catch(e => gate.show(`<h2>無法連線</h2><p class="err">${gEsc(e.message)}</p><p>請確認程式還在執行，再重新整理這個頁面。</p>`));
});
