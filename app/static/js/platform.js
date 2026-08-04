/* === 平台管理控制台：总览 / 租户 / 用户 / 运行审计 / 风控事件 ===
   仅平台管理员（JWT padm）可见，全部走 /v1/platform/* 跨租户 API */
const Platform = (() => {

  let tenantCache = [];  // [{id, name}] 供运行/风控页做租户名映射

  async function loadTenantNames() {
    if (tenantCache.length) return;
    try {
      tenantCache = await api('/platform/tenants?limit=500');
    } catch (_) { tenantCache = []; }
  }
  const tname = id => tenantCache.find(t => t.id === id)?.name || shortId(id);

  function show(view) {
    ({overview: renderOverview, tenants: renderTenants, users: renderUsers,
      runs: renderRuns, incidents: renderIncidents, gateway: renderGateway}[view] || renderOverview)();
  }

  /* ---------- 总览 ---------- */
  async function renderOverview() {
    const c = $('ovContent');
    c.innerHTML = '';
    const grid = el('div', {class: 'billing-grid'});
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '平台总览'),
      el('span', {class: 'spacer'}),
      el('button', {class: 'mini ghost', onclick: renderOverview}, '↻ 刷新')));
    c.appendChild(grid);
    try {
      const o = await api('/platform/overview');
      const card = (title, v, sub) => el('div', {class: 'card'},
        el('h3', {}, title),
        el('div', {style: 'font-size:26px;font-weight:650'}, String(v)),
        sub ? el('p', {class: 'dim'}, sub) : null);
      grid.append(
        card('租户总数', o.tenants, o.paused_tenants ? `其中 ${o.paused_tenants} 个被暂停` : '全部正常'),
        card('用户总数', o.users, o.disabled_users ? `其中 ${o.disabled_users} 个已禁用` : '无禁用用户'),
        card('活跃 Run', o.active_runs, `历史总计 ${o.total_runs}`),
        card('平台总 Token 消耗', (o.total_tokens || 0).toLocaleString(), '全部租户累计'));
    } catch (e) { toast(e.message, 'error'); }
  }

  /* ---------- 租户管理 ---------- */
  async function renderTenants() {
    const c = $('tenantContent');
    c.innerHTML = '';
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '租户管理'),
      el('span', {class: 'spacer'}),
      el('button', {class: 'mini ghost', onclick: renderTenants}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);
    holder.appendChild(dataTable({columns: [], rows: null}));
    try {
      const tenants = await api('/platform/tenants?limit=500');
      tenantCache = tenants;
      holder.innerHTML = '';
      holder.appendChild(dataTable({
        empty: '暂无租户',
        columns: [
          {key: 'name', label: '租户', render: t => el('span', {},
            el('b', {}, t.name || '—'), el('span', {class: 'dim'}, ' ' + (t.slug || '')))},
          {key: 'plan', label: '套餐', render: t => statusBadge(t.plan || 'none')},
          {key: 'billing_status', label: '计费状态'},
          {key: 'members', label: '成员'},
          {key: 'runs', label: 'Run 数'},
          {key: 'tokens', label: 'Token', render: t => (t.tokens || 0).toLocaleString()},
          {key: 'paused', label: '状态', render: t => t.paused
            ? el('span', {class: 'badge failed', title: t.pause_info?.reason || ''}, '已暂停')
            : el('span', {class: 'badge completed'}, '正常')},
          {key: 'created_at', label: '创建时间', render: t => fmtTime(t.created_at)},
          {key: '_act', label: '操作', sortable: false, render: t => el('span', {class: 'toolbar'},
            t.paused
              ? el('button', {class: 'mini', onclick: () => resumeTenant(t)}, '恢复')
              : el('button', {class: 'mini danger', onclick: () => pauseTenant(t)}, '暂停'),
            el('button', {class: 'mini ghost', onclick: () => setPlan(t)}, '套餐'))},
        ],
        rows: tenants,
      }));
    } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
  }

  async function pauseTenant(t) {
    const reason = await promptDlg(`暂停租户「${t.name}」的原因：`, '平台管理员手动暂停');
    if (reason === null) return;
    try {
      await api(`/platform/tenants/${t.id}/pause`, {method: 'POST',
        body: JSON.stringify({reason})});
      toast(`租户「${t.name}」已暂停`, 'success');
      renderTenants();
    } catch (e) { toast(e.message, 'error'); }
  }

  async function resumeTenant(t) {
    if (!await confirmDlg(`恢复租户「${t.name}」？被暂停的 Run 将重新入队。`)) return;
    try {
      const r = await api(`/platform/tenants/${t.id}/resume`, {method: 'POST'});
      toast(`已恢复，重新入队 Run：${r.runs_requeued}`, 'success');
      renderTenants();
    } catch (e) { toast(e.message, 'error'); }
  }

  async function setPlan(t) {
    const plans = ['free', 'pro', 'team', 'enterprise'];
    const sel = el('select', {}, ...plans.map(p =>
      el('option', {value: p, selected: p === t.plan}, p)));
    openModal(`修改套餐 — ${t.name}`, el('div', {class: 'form'},
      field('套餐', sel)), [
      el('button', {class: 'ghost', onclick: closeModal}, '取消'),
      el('button', {onclick: async () => {
        try {
          await api(`/platform/tenants/${t.id}/plan`, {method: 'PUT',
            body: JSON.stringify({plan: sel.value})});
          closeModal();
          toast('套餐已更新', 'success');
          renderTenants();
        } catch (e) { toast(e.message, 'error'); }
      }}, '确认'),
    ]);
  }

  /* ---------- 用户管理 ---------- */
  async function renderUsers() {
    const c = $('userContent');
    c.innerHTML = '';
    const kw = el('input', {type: 'text', placeholder: '搜索邮箱 / 姓名…'});
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '用户管理'), kw,
      el('button', {class: 'mini ghost', onclick: renderUsers}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);
    holder.appendChild(dataTable({columns: [], rows: null}));
    try {
      const users = await api('/platform/users?limit=500');
      const render = (list) => {
        holder.innerHTML = '';
        holder.appendChild(dataTable({
          empty: '暂无用户',
          columns: [
            {key: 'display_name', label: '用户', render: u => el('span', {},
              el('b', {}, u.display_name || '—'),
              u.is_platform_admin ? el('span', {class: 'badge'}, ' 平台管理员') : null)},
            {key: 'email', label: '邮箱 / 手机', render: u =>
              u.email || u.phone || '—'},
            {key: 'tenants', label: '所属租户', sortable: false, render: u =>
              u.tenants.length
                ? u.tenants.map(m => `${m.name || shortId(m.id)}（${m.role}）`).join(', ')
                : '—'},
            {key: 'disabled', label: '状态', render: u => u.disabled
              ? el('span', {class: 'badge failed', title: u.disabled_at ? fmtTime(u.disabled_at) : ''}, '已禁用')
              : el('span', {class: 'badge completed'}, '正常')},
            {key: 'created_at', label: '注册时间', render: u => fmtTime(u.created_at)},
            {key: '_act', label: '操作', sortable: false, render: u => el('span', {class: 'toolbar'},
              u.disabled
                ? el('button', {class: 'mini', onclick: () => setUser(u, 'enable')}, '启用')
                : el('button', {class: 'mini danger', onclick: () => setUser(u, 'disable')}, '禁用'),
              el('button', {class: 'mini ghost', onclick: () => setPadm(u)},
                u.is_platform_admin ? '撤销管理员' : '设为管理员'))},
          ],
          rows: list,
        }));
      };
      render(users);
      kw.addEventListener('input', () => {
        const q = kw.value.trim().toLowerCase();
        render(q ? users.filter(u => (u.email || '').toLowerCase().includes(q)
          || (u.display_name || '').toLowerCase().includes(q)) : users);
      });
    } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
  }

  async function setUser(u, action) {
    const msg = action === 'disable'
      ? `禁用用户「${u.display_name || u.email}」？禁用后其登录与所有 API 请求将被拒绝。`
      : `启用用户「${u.display_name || u.email}」？`;
    if (!await confirmDlg(msg)) return;
    try {
      await api(`/platform/users/${u.id}/${action}`, {method: 'POST'});
      toast(action === 'disable' ? '用户已禁用' : '用户已启用', 'success');
      renderUsers();
    } catch (e) { toast(e.message, 'error'); }
  }

  async function setPadm(u) {
    const grant = !u.is_platform_admin;
    const msg = grant
      ? `授予「${u.display_name || u.email}」平台管理员权限？对方将获得全平台读写控制权。`
      : `撤销「${u.display_name || u.email}」的平台管理员权限？`;
    if (!await confirmDlg(msg)) return;
    try {
      await api(`/platform/users/${u.id}/platform-admin`, {method: 'PUT',
        body: JSON.stringify({grant})});
      toast(grant ? '已授予平台管理员' : '已撤销平台管理员', 'success');
      renderUsers();
    } catch (e) { toast(e.message, 'error'); }
  }

  /* ---------- 跨租户运行审计 ---------- */
  let runsTenant = '', runsStatus = '';

  async function renderRuns() {
    const c = $('pRunsContent');
    c.innerHTML = '';
    await loadTenantNames();
    const tSel = el('select', {onchange: () => { runsTenant = tSel.value; refresh(); }},
      el('option', {value: ''}, '全部租户'),
      ...tenantCache.map(t => el('option', {value: t.id, selected: t.id === runsTenant},
        t.name || shortId(t.id))));
    const sSel = el('select', {onchange: () => { runsStatus = sSel.value; refresh(); }},
      ...['', 'queued', 'running', 'paused', 'awaiting_approval', 'completed', 'failed', 'cancelled']
        .map(s => el('option', {value: s, selected: s === runsStatus}, s || '全部状态')));
    c.appendChild(el('div', {class: 'toolbar'}, tSel, sSel,
      el('button', {class: 'mini ghost', onclick: refresh}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);

    async function refresh() {
      holder.innerHTML = '';
      holder.appendChild(dataTable({columns: [], rows: null}));
      try {
        const q = new URLSearchParams({limit: 100});
        if (runsTenant) q.set('tenant_id', runsTenant);
        if (runsStatus) q.set('status', runsStatus);
        const runs = await api('/platform/runs?' + q);
        holder.innerHTML = '';
        holder.appendChild(dataTable({
          empty: '暂无 Run',
          columns: [
            {key: 'id', label: 'Run', render: r => el('code', {title: r.id}, shortId(r.id))},
            {key: 'tenant_id', label: '租户', render: r => tname(r.tenant_id)},
            {key: 'status', label: '状态', render: r => statusBadge(r.status?.value || r.status)},
            {key: 'usage', label: '用量', sortable: false, render: r =>
              r.usage?.tokens != null ? `${r.usage.tokens} tokens` : '—'},
            {key: 'error', label: '错误', sortable: false, render: r =>
              r.error ? el('span', {class: 'dim', title: r.error},
                r.error.slice(0, 40) + (r.error.length > 40 ? '…' : '')) : '—'},
            {key: 'created_at', label: '创建时间', render: r => fmtTime(r.created_at)},
          ],
          rows: runs,
        }));
      } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
    }
    refresh();
  }

  /* ---------- 跨租户风控事件 ---------- */
  let incTenant = '';

  async function renderIncidents() {
    const c = $('incContent');
    c.innerHTML = '';
    await loadTenantNames();
    const tSel = el('select', {onchange: () => { incTenant = tSel.value; refresh(); }},
      el('option', {value: ''}, '全部租户'),
      ...tenantCache.map(t => el('option', {value: t.id, selected: t.id === incTenant},
        t.name || shortId(t.id))));
    c.appendChild(el('div', {class: 'toolbar'}, tSel,
      el('button', {class: 'mini ghost', onclick: refresh}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);

    async function refresh() {
      holder.innerHTML = '';
      holder.appendChild(dataTable({columns: [], rows: null}));
      try {
        const q = incTenant ? `?tenant_id=${incTenant}&limit=100` : '?limit=100';
        const incs = await api('/platform/incidents' + q);
        holder.innerHTML = '';
        holder.appendChild(dataTable({
          empty: '暂无风控事件',
          columns: [
            {key: 'rule_name', label: '规则'},
            {key: 'tenant_id', label: '租户', render: i => tname(i.tenant_id)},
            {key: 'severity', label: '严重度', render: i => statusBadge(i.severity)},
            {key: 'action', label: '动作'},
            {key: 'action_executed', label: '已执行', render: i =>
              i.action_executed ? '✔' : '✘'},
            {key: 'created_at', label: '时间', render: i => fmtTime(i.created_at)},
          ],
          rows: incs,
        }));
      } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
    }
    refresh();
  }

  /* ---------- 模型网关（new-api）与租户模型策略 ---------- */
  async function renderGateway() {
    const c = $('gwContent');
    c.innerHTML = '';
    await loadTenantNames();
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '模型网关'),
      el('span', {class: 'spacer'}),
      el('button', {class: 'mini ghost', onclick: renderGateway}, '↻ 刷新')));
    const grid = el('div', {class: 'billing-grid'});
    c.appendChild(grid);
    let gw = {};
    try {
      gw = await api('/platform/gateway-status');
    } catch (e) { toast(e.message, 'error'); }
    const card = (title, v, sub) => el('div', {class: 'card'},
      el('h3', {}, title),
      el('div', {style: 'font-size:26px;font-weight:650'}, String(v)),
      sub ? el('p', {class: 'dim'}, sub) : null);
    grid.append(
      card('网关状态', gw.ok ? '在线' : '离线',
        gw.ok ? (gw.public_url || gw.base_url) : (gw.error || 'NEWAPI_* 未配置')),
      card('可用模型', (gw.models || []).length, (gw.models || []).slice(0, 6).join(', ')
        + ((gw.models || []).length > 6 ? '…' : '') || '尚未接入渠道'),
      card('全平台 Token 消耗', (gw.tokens_used_total || 0).toLocaleString(),
        '跨租户令牌累计（月度周期内）'));
    if (gw.public_url) {
      c.appendChild(el('div', {class: 'toolbar'},
        el('h3', {}, '网关控制台'),
        el('a', {class: 'mini ghost', href: gw.public_url,
          target: '_blank', rel: 'noopener',
          style: 'text-decoration:none'}, '↗ 新窗口打开')));
      const frame = el('iframe', {
        src: gw.public_url,
        style: 'width:100%;height:640px;border:1px solid #1d2a40;border-radius:12px;background:#fff'});
      c.appendChild(frame);
    }
    /* 租户模型策略 */
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '租户模型策略')));
    const tSel = el('select', {},
      el('option', {value: ''}, '选择租户…'),
      ...tenantCache.map(t => el('option', {value: t.id}, t.name || shortId(t.id))));
    const holder = el('div', {});
    tSel.addEventListener('change', () => {
      holder.innerHTML = '';
      if (tSel.value) loadPolicy(tSel.value, holder);
    });
    c.appendChild(el('div', {class: 'form'}, field('租户', tSel)));
    c.appendChild(holder);
  }

  async function loadPolicy(tenantId, holder) {
    holder.innerHTML = '';
    let p;
    try { p = await api(`/platform/model-policy?tenant_id=${tenantId}`); }
    catch (e) { toast(e.message, 'error'); return; }
    const allowed = new Set(p.allowed_models || []);
    const boxes = (p.available_models || []).map(m => {
      const cb = el('input', {type: 'checkbox', checked: allowed.has(m)});
      return {m, cb, label: el('label', {style: 'display:inline-flex;gap:6px;margin:4px 12px 4px 0;align-items:center'}, cb, m)};
    });
    const quota = el('input', {type: 'number', min: '0', step: '1000',
      value: String(p.monthly_token_quota || 0), style: 'width:180px'});
    holder.appendChild(el('div', {class: 'card'},
      el('p', {class: 'dim'}, '勾选允许的模型（不勾选 = 不限制）；月配额 0 = 不限量。'
        + ` 当前已用 ${Number(p.tokens_used || 0).toLocaleString()} tokens，周期至 ${p.quota_period_end ? fmtTime(p.quota_period_end) : '—'}`),
      el('div', {style: 'margin:8px 0'}, ...boxes.map(b => b.label)),
      el('div', {class: 'form'}, field('月度 Token 配额', quota)),
      el('button', {onclick: async () => {
        try {
          await api(`/platform/model-policy?tenant_id=${tenantId}`, {method: 'PUT',
            body: JSON.stringify({
              allowed_models: boxes.filter(b => b.cb.checked).map(b => b.m),
              monthly_token_quota: Math.max(0, parseInt(quota.value || '0', 10)),
            })});
          toast('租户模型策略已保存', 'success');
          loadPolicy(tenantId, holder);
        } catch (e) { toast(e.message, 'error'); }
      }}, '保存策略')));
  }

  /* 简易输入弹窗（暂停原因） */
  function promptDlg(title, def = '') {
    return new Promise(resolve => {
      const inp = el('input', {type: 'text', value: def});
      openModal(title, el('div', {class: 'form'}, inp), [
        el('button', {class: 'ghost', onclick: () => { closeModal(); resolve(null); }}, '取消'),
        el('button', {onclick: () => { closeModal(); resolve(inp.value.trim() || def); }}, '确认'),
      ]);
    });
  }

  return {show};
})();
