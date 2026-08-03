/* === 登录 / boot / 路由 / 角色 gating / 暂停状态轮询 === */
const Auth = (() => {

  function pickTenant(tenants) {
    return new Promise(resolve => {
      openModal('选择租户', el('div', {class: 'form'},
        ...tenants.map(t => el('button', {class: 'ghost', onclick: () => {
          closeModal();
          resolve(t);
        }}, `${t.name || shortId(t.id)}（${t.role}）`))), []);
    });
  }

  /* 登录成功后的公共处理：多租户选择 + 会话落存；repick 用于多租户重新选定 */
  async function finishLogin(r, repick) {
    let tenants = Array.isArray(r.tenants) ? r.tenants : [];
    if (!tenants.length) {
      try {
        const claims = JSON.parse(atob((r.access_token || r.token).split('.')[1]
          .replace(/-/g, '+').replace(/_/g, '/')));
        tenants = [{id: claims.tid, name: '', role: claims.role || 'member'}];
      } catch (_) {
        tenants = [{id: '', name: '', role: 'member'}];
      }
    }
    localStorage.setItem('tenants', JSON.stringify(tenants));

    const picked = tenants.length > 1 ? await pickTenant(tenants) : tenants[0];
    if (tenants.length > 1 && picked?.id && repick) {
      const r2 = await repick(picked.id, r);
      if (r2) {
        r = r2;
        if (Array.isArray(r2.tenants)) {
          tenants = r2.tenants;
          localStorage.setItem('tenants', JSON.stringify(tenants));
        }
      }
    }

    S.token = r.access_token || r.token;
    const t = picked || tenants[0] || {};
    S.tenantId = t.id || '';
    S.userRole = t.role || 'member';
    localStorage.setItem('token', S.token);
    localStorage.setItem('tenantId', S.tenantId);
    localStorage.setItem('userRole', S.userRole);
    localStorage.setItem('tenantName', t.name || '');
    if (r.refresh_token) localStorage.setItem('refresh', r.refresh_token);
    return r;
  }

  async function login() {
    try {
      const creds = {email: $('loginEmail').value, password: $('loginPwd').value};
      let r = await api('/auth/login', {method: 'POST', body: JSON.stringify(creds)});
      await finishLogin(r, tid => api('/auth/login', {method: 'POST',
        body: JSON.stringify({...creds, tenant_id: tid})}));
      $('loginErr').textContent = '';
      boot();
    } catch (e) { $('loginErr').textContent = e.message; }
  }

  /* 验证码登录（邮箱/手机号，海外用户主路径）；未注册时后端自动创建账号 */
  async function loginCode() {
    try {
      const email = $('loginEmail').value.trim();
      const code = $('loginCode') ? $('loginCode').value.trim() : '';
      if (!email || !code) {
        $('loginErr').textContent = '请输入邮箱/手机号和验证码';
        return;
      }
      let r = await api('/auth/login-code', {method: 'POST',
        body: JSON.stringify({email, code})});
      await finishLogin(r, async (tid, cur) => {
        // 验证码登录无密码，切换租户用 switch-tenant
        S.token = cur.access_token || cur.token;
        localStorage.setItem('token', S.token);
        return api('/auth/switch-tenant', {method: 'POST',
          body: JSON.stringify({tenant_id: tid})});
      });
      $('loginErr').textContent = '';
      boot();
    } catch (e) { $('loginErr').textContent = e.message; }
  }

  /* 发送验证码（邮箱/短信，60s 冷却） */
  let _codeCd = 0;
  async function sendCode() {
    const email = $('loginEmail').value.trim();
    if (!email) { $('loginErr').textContent = '请先输入邮箱或手机号'; return; }
    if (_codeCd > 0) return;
    const btn = $('sendCodeBtn');
    try {
      await api('/auth/email-code', {method: 'POST', body: JSON.stringify({email})});
      $('loginErr').textContent = '';
      toast(/^[+\d\s-]+$/.test(email) ? '验证码已发送，请查收短信' : '验证码已发送，请查收邮件');
      if (btn) {
        _codeCd = 60;
        btn.disabled = true;
        const timer = setInterval(() => {
          _codeCd--;
          btn.textContent = _codeCd > 0 ? `重新发送(${_codeCd})` : '发送验证码';
          if (_codeCd <= 0) { clearInterval(timer); btn.disabled = false; }
        }, 1000);
        btn.textContent = `重新发送(${_codeCd})`;
      }
    } catch (e) { $('loginErr').textContent = e.message; }
  }

  async function register() {
    try {
      const email = $('loginEmail').value;
      const code = $('loginCode') ? $('loginCode').value.trim() : '';
      const name = (email.split('@')[0] || 'tenant').slice(0, 32);
      await api('/auth/register', {method: 'POST', body: JSON.stringify({
        email, password: $('loginPwd').value, code,
        tenant_name: name.length >= 2 ? name : 'mytenant'})});
      await login();
    } catch (e) { $('loginErr').textContent = e.message; }
  }

  function logout() {
    try { api('/auth/logout', {method: 'POST'}).catch(() => {}); } catch (_) {}
    localStorage.clear();
    location.hash = '';
    location.reload();
  }

  /* 双端架构：desktop = 桌面端工作台（聊天/运行/产物/审批）；
     admin = 管理端控制台（运维/风控/策略/计费），仅 admin 可用 */
  const VIEWS = APP_MODE === 'admin'
    ? {ops: 'Ops', risk: 'Risk', config: 'Config'}
    : {chat: null, workbench: 'Workbench'};
  const DEFAULT_VIEW = APP_MODE === 'admin' ? 'ops' : 'chat';
  const DEFAULT_SUB = APP_MODE === 'admin' ? 'runs' : '';

  function route() {
    runCleanup();
    const parts = location.hash.split('/');
    let view = parts[1] || DEFAULT_VIEW, sub = parts[2] || '';
    if (APP_MODE === 'admin' && !isAdmin()) {
      toast('当前账号无管理端权限，已跳转桌面端', 'error');
      location.href = '/';
      return;
    }
    if (!(view in VIEWS)) view = DEFAULT_VIEW;
    S.currentView = view;
    document.querySelectorAll('.view').forEach(v => v.classList.add('hidden'));
    $('view-' + view).classList.remove('hidden');
    document.querySelectorAll('#mainNav a').forEach(a =>
      a.classList.toggle('active', a.dataset.view === view));
    if (view === 'ops') Ops.show(sub || 'runs');
    if (view === 'risk') Risk.show(sub || 'rules');
    if (view === 'config') Config.show(sub || 'policy');
    if (view === 'workbench') Workbench.show(sub || 'artifacts');
    if (view === 'chat' && window.Chat) Chat.pollSide();
  }

  let pausePoll = null;

  async function pollPauseStatus() {
    if (!isAdmin()) return;
    try {
      const st = await api('/risk/pause/status');
      const b = $('tenantBanner');
      if (st.tenant_paused) {
        b.className = 'banner critical show';
        b.innerHTML = '';
        b.append(
          `⛔ 租户已被风控暂停：${st.pause_info?.reason || st.pause_info?.rule || ''}` +
          (st.pause_ttl_seconds ? `（${Math.ceil(st.pause_ttl_seconds / 60)} 分钟后自动恢复）` : '（需手动解除）') +
          `　暂停中 Run：${st.paused_run_count}　`);
        b.appendChild(window.Risk
          ? el('button', {class: 'mini', onclick: Risk.unpauseTenant}, '解除暂停')
          : el('a', {href: '/admin/', class: 'banner-link'}, '前往管理端处理'));
        b.appendChild(el('a', {href: APP_MODE === 'admin' ? '#/risk/pause' : '/admin/#/risk/pause', class: 'banner-link'}, '查看详情'));
        if ($('sendBtn')) $('sendBtn').disabled = true;
      } else {
        b.className = 'banner';
        if (st.throttle) {
          b.className = 'banner warning show';
          b.textContent = `⚠️ 租户被风控限流：最大并发 ${st.throttle.max_concurrent_runs}`;
        }
        if (!S.curRun && $('sendBtn')) $('sendBtn').disabled = false;
      }
    } catch (_) {}
  }

  /* OAuth 社交登录：加载可用 provider 按钮（GitHub/Google，未配置时隐藏） */
  async function loadOAuthButtons() {
    const box = $('oauthBtns');
    if (!box) return;
    try {
      const r = await api('/auth/oauth/providers');
      const names = {github: 'GitHub', google: 'Google'};
      box.innerHTML = '';
      (r.providers || []).forEach(p => box.appendChild(
        el('button', {class: 'ghost oauth-btn', onclick: () => {
          location.href = API_BASE + '/v1/auth/oauth/' + p + '/start';
        }}, `Continue with ${names[p] || p}`)));
    } catch (_) {}
  }

  /* OAuth 回跳：token 经 URL fragment 传入（不落服务端日志） */
  function handleOAuthReturn() {
    const raw = location.hash.slice(1);
    if (!raw.startsWith('oauth_')) return;
    const p = new URLSearchParams(raw);
    location.hash = '';
    const err = p.get('oauth_error');
    if (err) {
      document.addEventListener('DOMContentLoaded', () => {
        const msgs = {provider_denied: '授权被拒绝', invalid_state: '登录状态已过期，请重试',
                      oauth_exchange_failed: '第三方登录失败，请重试'};
        if ($('loginErr')) $('loginErr').textContent = msgs[err] || ('社交登录失败：' + err);
      });
      return;
    }
    const tok = p.get('oauth_token');
    if (!tok) return;
    let tenants = [];
    try { tenants = JSON.parse(p.get('oauth_tenants') || '[]'); } catch (_) {}
    const t = tenants[0] || {};
    S.token = tok;
    S.tenantId = t.id || '';
    S.userRole = t.role || 'member';
    localStorage.setItem('token', tok);
    localStorage.setItem('tenants', JSON.stringify(tenants));
    localStorage.setItem('tenantId', S.tenantId);
    localStorage.setItem('userRole', S.userRole);
    localStorage.setItem('tenantName', t.name || '');
    if (p.get('oauth_refresh')) localStorage.setItem('refresh', p.get('oauth_refresh'));
  }

  async function boot() {
    if (!S.token) {
      $('login').classList.remove('hidden');
      showAppShell(false);
      return;
    }
    document.body.classList.toggle('is-admin', isAdmin());
    if (APP_MODE === 'admin' && !isAdmin()) {
      $('login').classList.add('hidden');
      showAppShell(true);
      $('mainNav').classList.add('hidden');
      $('main').innerHTML = '<div class="chat-empty">' +
        '<p class="eyebrow">Admin console</p>' +
        '<h2>无管理端权限</h2>' +
        '<p>管理控制台仅对租户 owner / admin 开放，当前角色：' + esc(S.userRole) + '。</p>' +
        '<div class="prompt-hints"><button onclick="location.href=\'/\'">前往官网下载客户端</button></div>' +
        '</div>';
      return;
    }
    try {
      if (APP_MODE === 'desktop') {
        const ws = await api('/workspaces');
        $('wsSel').innerHTML = ws.length
          ? ws.map(w => `<option value="${esc(w.id)}" ${w.id === S.workspaceId ? 'selected' : ''}>${esc(w.name)}</option>`).join('')
          : '<option value="">— 无工作区 —</option>';
        S.workspaceId = S.workspaceId || ws[0]?.id || null;
        if (S.workspaceId) localStorage.setItem('workspaceId', S.workspaceId);
      } else {
        await api('/policy').catch(() => null);  // 仅验证 token 有效性（401 会由 api() 统一处理）
      }
      $('login').classList.add('hidden');
      showAppShell(true);

      $('who').textContent = '';
      $('who').append(`${localStorage.getItem('tenantName') || S.tenantId || ''}（${S.userRole}）`);
      try {  // 平台管理员标识（JWT padm claim，可创建平台级风控规则）
        const claims = JSON.parse(atob(S.token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')));
        if (claims.padm === true) {
          $('who').appendChild(el('span', {class: 'badge', title: '平台管理员'}, ' 平台管理员'));
        }
      } catch (_) {}
      const tenants = JSON.parse(localStorage.getItem('tenants') || '[]');
      if (tenants.length > 1) {
        $('who').appendChild(el('a', {href: '#', class: 'banner-link',
          onclick: async ev => {
            ev.preventDefault();
            if (await confirmDlg('切换租户需要重新登录，继续？')) logout();
          }}, ' 切换租户'));
      }

      window.addEventListener('hashchange', route);
      if (!location.hash) location.hash = '#/' + DEFAULT_VIEW + (DEFAULT_SUB ? '/' + DEFAULT_SUB : '');
      route();
      if (APP_MODE === 'desktop' && window.Chat) Chat.init();
      pollPauseStatus();
      if (pausePoll) clearInterval(pausePoll);
      pausePoll = setInterval(pollPauseStatus, 30000);
    } catch (e) {
      if (e.status !== 401) toast(e.message, 'error');
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    ['loginEmail', 'loginPwd'].forEach(id =>
      $(id).addEventListener('keydown', e => { if (e.key === 'Enter') login(); }));
    loadOAuthButtons();
    boot();
  });
  handleOAuthReturn();

  return {login, loginCode, sendCode, register, logout, boot, route, pollPauseStatus};
})();
