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
       runs: renderRuns, incidents: renderIncidents, gateway: renderGateway
       }[view] || renderOverview)();
  }

  const PO_ZH = {draft: '草稿', ordered: '已下单', partial: '部分到仓',
                 received: '已收齐', cancelled: '已取消'};

  const money = (cents, cur = 'USD') => `${cur} ${(cents / 100).toFixed(2)}`;

  /* ---------- 总览 ---------- */
  let ovTenantFilter = '';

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
      const qs = new URLSearchParams({by_tenant: '1'});
      if (ovTenantFilter) qs.set('tenant_id', ovTenantFilter);
      const o = await api('/platform/overview?' + qs);
      const card = (title, v, sub) => el('div', {class: 'card'},
        el('h3', {}, title),
        el('div', {style: 'font-size:26px;font-weight:650'}, String(v)),
        sub ? el('p', {class: 'dim'}, sub) : null);
      grid.append(
        card('租户总数', o.tenants, o.paused_tenants ? `其中 ${o.paused_tenants} 个被暂停` : '全部正常'),
        card('用户总数', o.users, o.disabled_users ? `其中 ${o.disabled_users} 个已禁用` : '无禁用用户'),
        card('活跃 Run', o.active_runs, `历史总计 ${o.total_runs}`),
        card('平台总 Token 消耗', (o.total_tokens || 0).toLocaleString(), '全部租户累计'));
      if (o.shop) {
        const st = o.shop.store_status || 'greenfield';
        const stLabel = o.shop.store_status_label
          || (st === 'active' ? '营业中' : '未开张');
        c.appendChild(el('div', {class: 'toolbar'},
          el('h3', {}, '🛍️ 商城'),
          el('span', {class: st === 'greenfield' ? 'badge' : 'badge completed',
            title: st === 'greenfield'
              ? '尚无真实成交，trend 全 0 属正常未开张，非故障'
              : '已有真实成交'}, stLabel)));
        const g2 = el('div', {class: 'billing-grid'});
        c.appendChild(g2);
        g2.append(
          card('累计 GMV', money(o.shop.gmv_cents),
            st === 'greenfield' ? '未开张 · 非故障零单' : '已支付订单（含履约中）'),
          card('今日订单', o.shop.orders_today, '按 UTC 自然日'),
          card('待发货', o.shop.pending_ship, o.shop.pending_ship ? '请尽快处理' : '无积压'),
          card('售后待处理', o.shop.open_refunds, o.shop.open_refunds ? '前往售后审批处理' : '无待处理'),
          card('低库存商品', o.shop.low_stock, `阈值 ≤ ${5} 件`));
        const byTenant = o.shop.by_tenant || [];
        if (byTenant.length) {
          c.appendChild(el('div', {class: 'toolbar'},
            el('h3', {}, '分租户市场'),
            el('span', {class: 'spacer'}),
            el('button', {
              class: 'mini' + (ovTenantFilter ? ' ghost' : ''),
              onclick: () => { ovTenantFilter = ''; renderOverview(); },
            }, '全部')));
          const holder = el('div', {});
          c.appendChild(holder);
          holder.appendChild(dataTable({
            empty: '暂无租户',
            columns: [
              {key: 'tenant_name', label: '租户',
               render: r => el('span', {}, r.tenant_name,
                 el('code', {class: 'dim'}, ' ' + (r.slug || '')))},
              {key: 'store_status', label: '状态', render: r =>
                el('span', {class: r.store_status === 'greenfield'
                  ? 'badge' : 'badge completed'},
                  r.store_status === 'greenfield' ? '未开张' : '营业中')},
              {key: 'gmv_cents', label: 'GMV',
               render: r => money(r.gmv_cents)},
              {key: 'orders', label: '成交单'},
              {key: 'low_stock', label: '低库存'},
              {key: '_act', label: '下钻', sortable: false, render: r =>
                el('button', {class: 'mini ghost', onclick: () => {
                  ovTenantFilter = r.tenant_id; renderOverview();
                }}, ovTenantFilter === r.tenant_id ? '当前' : '查看')},
            ],
            rows: byTenant,
          }));
        }
        const auto = o.shop.automation || {};
        const gAuto = el('div', {class: 'billing-grid'});
        c.appendChild(el('div', {class: 'toolbar'},
          el('h3', {}, '⚙️ 运营自动化'),
          el('span', {class: 'spacer'}),
          el('button', {class: 'mini', onclick: async () => {
            try {
              await api('/platform/automation/run', {
                method: 'POST',
                body: JSON.stringify({kinds: ['low_stock_patrol', 'fx_reprice']}),
              });
              toast('自动化已触发', 'success');
              renderOverview();
            } catch (e) { toast(e.message, 'error'); }
          }}, '立即巡检')));
        c.appendChild(gAuto);
        gAuto.append(
          card('自动化执行', auto.total_runs || 0,
            `进行中 ${auto.active_runs || 0}`),
          card('今日动作', auto.actions_today || 0, '告警 / 草稿 PO / 汇率'));
        // 近 7 日 GMV 趋势（纯 CSS 柱状图）
        const trend = o.shop.trend || [];
        if (trend.length) {
          const max = Math.max(...trend.map(d => d.gmv_cents), 1);
          const chart = el('div', {style: 'display:flex;align-items:flex-end;gap:10px;height:130px;padding:14px 12px 6px;border:1px solid rgba(128,128,128,.25);border-radius:8px'});
          trend.forEach(d => {
            const h = Math.max(4, Math.round(d.gmv_cents / max * 100));
            chart.appendChild(el('div', {style: 'flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;gap:4px;height:100%'},
              el('div', {title: `${d.date}：${d.orders} 单 / ${money(d.gmv_cents)}`,
                         style: `width:55%;height:${h}px;background:linear-gradient(180deg,#5b8def,#3f6fd8);border-radius:3px 3px 0 0;cursor:default`}),
              el('span', {class: 'dim', style: 'font-size:11px'}, d.date)));
          });
          c.appendChild(el('div', {class: 'toolbar'}, el('h3', {}, '📈 近 7 日 GMV 趋势')));
          c.appendChild(chart);
        }
        const funnel = o.shop.funnel || {};
        const steps = [
          ['product_view', '商品详情'],
          ['add_to_cart', '加入购物车'],
          ['begin_checkout', '发起结算'],
          ['payment_redirect', '到达支付'],
          ['payment_success', '支付成功'],
          ['payment_fail', '支付失败'],
        ];
        const fGrid = el('div', {class: 'billing-grid'});
        steps.forEach(([k, label]) => fGrid.appendChild(
          card(label, funnel[k] || 0, '近 7 日漏斗')));
        c.appendChild(el('div', {class: 'toolbar'},
          el('h3', {}, '🛒 下单/支付漏斗（近 7 日）')));
        c.appendChild(fGrid);
      }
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

  /* ---------- 跨境商城：商品与运费分区 ---------- */
  let zonesCache = [];
  let categoriesCache = [];

  async function renderProducts() {
    const c = $('prodContent');
    c.innerHTML = '';
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '🛍️ 商品管理'),
      el('span', {class: 'spacer'}),
      el('button', {class: 'mini ghost', onclick: zonesDlg}, '运费分区'),
      el('button', {class: 'mini ghost', onclick: taxRulesDlg}, '税费与关税'),
      el('button', {class: 'mini ghost', onclick: categoriesDlg}, '商品分类'),
      el('button', {class: 'mini ghost', onclick: reviewsDlg}, '评价审核'),
      el('button', {class: 'mini ghost', onclick: returnsDlg}, '退货管理'),
      el('button', {class: 'mini', onclick: () => productDlg(null)}, '+ 新增商品'),
      el('button', {class: 'mini ghost', onclick: renderProducts}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);
    holder.appendChild(dataTable({columns: [], rows: null}));
    try {
      const [pd, zd, cd] = await Promise.all([
        api('/platform/products'), api('/platform/shipping-zones'),
        api('/platform/categories').catch(() => ({categories: []}))]);
      zonesCache = zd.zones || [];
      categoriesCache = cd.categories || [];
      const lowThr = pd.low_stock_threshold ?? 5;
      const zname = id => zonesCache.find(z => z.id === id)?.name || '—';
      holder.innerHTML = '';
      holder.appendChild(dataTable({
        empty: '暂无商品，点右上「新增商品」上架',
        columns: [
          {key: 'name', label: '商品', render: p => el('span', {},
            el('b', {}, p.name),
            !p.active ? el('span', {class: 'badge failed'}, ' 已下架') : null)},
          {key: 'price_cents', label: '价格', render: p => money(p.price_cents, p.currency)},
          {key: 'stock', label: '库存', render: p =>
            p.stock <= lowThr
              ? el('span', {}, String(p.stock), ' ',
                  el('span', {class: 'badge failed'}, '低库存'))
              : String(p.stock)},
          {key: 'zone_id', label: '运费分区', render: p => zname(p.zone_id)},
          {key: 'payment_provider', label: '收款渠道', render: p =>
            (p.payment_provider || 'waffo') === 'stripe'
              ? el('span', {class: 'badge success'}, 'Stripe')
              : (p.waffo_product_id ? el('span', {class: 'badge'}, 'Waffo')
                 : el('span', {class: 'badge failed'}, '未配置'))},
          {key: 'compliance_required', label: '合规', sortable: false, render: p => {
            const certs = p.certifications || [];
            if (!certs.length) {
              // 声称合规/含电池却没有证书，是上不了架的状态，必须一眼可见
              return (p.compliance_required || p.battery)
                ? el('span', {class: 'badge failed'}, '缺证书')
                : el('span', {class: 'dim'}, '—');
            }
            return el('span', {title: certs.map(c => c.type).join(', ')},
              el('span', {class: 'badge success'}, `${certs.length} 证书`),
              p.battery ? el('span', {class: 'badge'}, ' 电池') : null);
          }},
          {key: 'created_at', label: '创建', render: p => fmtTime(p.created_at)},
          {key: '_act', label: '操作', sortable: false, render: p => el('span', {class: 'toolbar'},
            el('button', {class: 'mini ghost', onclick: () => productDlg(p)}, '编辑'),
            el('button', {class: 'mini ghost', onclick: () => variantsDlg(p)}, '规格'),
            el('button', {class: 'mini danger', onclick: () => delProduct(p)}, '删除'))},
        ],
        rows: pd.products,
      }));
    } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
  }

  async function delProduct(p) {
    if (!await confirmDlg(`删除商品「${p.name}」？历史订单持快照不受影响。`)) return;
    try {
      await api(`/platform/products/${p.id}`, {method: 'DELETE'});
      toast('商品已删除', 'success');
      renderProducts();
    } catch (e) { toast(e.message, 'error'); }
  }

  /* 证书录入器：合规字段没有录入界面，运营就只能把 compliance_required
     留成 false，于是「描述写着 CE/FCC 认证、certifications 为空」成了唯一
     可保存的状态。这里把证书做成可增删的结构化行，让证书真正能落库。 */
  function certificationsEditor(initial) {
    const rows = [];
    const list = el('div', {});
    const wrap = el('div', {}, list);

    const addRow = (c = {}) => {
      const type = el('input', {type: 'text', value: c.type || '',
        placeholder: 'FCC / CE / UN38.3', style: 'width:110px'});
      const number = el('input', {type: 'text', value: c.number || '',
        placeholder: '证书编号', style: 'width:150px'});
      const expires = el('input', {type: 'text',
        value: (c.expires_at || '').slice(0, 10),
        placeholder: '2027-12-31', style: 'width:110px'});
      const markets = el('input', {type: 'text',
        value: (c.markets || []).join(','),
        placeholder: 'US,EU', style: 'width:110px'});
      const row = el('div', {style: 'display:flex;gap:6px;align-items:center;' +
        'padding:4px 0;flex-wrap:wrap'},
        type, number, expires, markets,
        el('button', {class: 'mini danger', onclick: () => {
          rows.splice(rows.indexOf(entry), 1);
          row.remove();
        }}, '移除'));
      const entry = {type, number, expires, markets};
      rows.push(entry);
      list.appendChild(row);
    };

    (initial || []).forEach(addRow);
    wrap.appendChild(el('div', {class: 'toolbar', style: 'margin-top:4px'},
      el('button', {class: 'mini ghost', onclick: () => addRow()}, '+ 添加证书'),
      el('span', {class: 'dim'}, '类型 / 编号 / 到期日 / 适用市场（逗号分隔）')));

    wrap.value = () => rows
      .map(r => ({
        type: r.type.value.trim(),
        number: r.number.value.trim(),
        expires_at: r.expires.value.trim(),
        markets: r.markets.value.split(',')
          .map(s => s.trim().toUpperCase()).filter(Boolean),
      }))
      .filter(c => c.type || c.number);      // 空白行不提交
    return wrap;
  }

  function productDlg(p) {
    const v = p || {};
    const inp = {};
    const mk = (key, label, val = '', type = 'text', hint = '') => {
      inp[key] = el('input', {type, value: String(val ?? '')});
      return field(label, inp[key], hint);
    };
    const zoneSel = el('select', {},
      el('option', {value: ''}, '不限分区（按国家匹配全部分区）'),
      ...zonesCache.map(z => el('option', {value: z.id,
        selected: v.zone_id === z.id}, z.name)));
    const catSel = el('select', {},
      el('option', {value: ''}, '未分类'),
      ...categoriesCache.map(c => el('option', {value: c.id,
        selected: v.category_id === c.id},
        (c.parent_id ? '· ' : '') + c.name)));
    const complianceCb = el('input', {type: 'checkbox',
      checked: Boolean(v.compliance_required)});
    const batteryCb = el('input', {type: 'checkbox', checked: Boolean(v.battery)});
    const certs = certificationsEditor(v.certifications);
    const prov = v.payment_provider || 'waffo';
    const providerSel = el('select', {},
      el('option', {value: 'stripe', selected: prov === 'stripe'},
        'Stripe（实体商品，推荐）'),
      el('option', {value: 'waffo', selected: prov === 'waffo'},
        'Waffo（仅数字商品）'));
    const activeCb = el('input', {type: 'checkbox', checked: v.active !== false});
    openModal(p ? `编辑商品 — ${p.name}` : '新增商品', el('div', {class: 'form'},
      mk('name', '名称 *', v.name),
      mk('description', '描述', v.description),
      mk('image_url', '图片 URL', v.image_url),
      el('div', {style: 'margin:-6px 0 8px'},
        el('button', {class: 'mini ghost', onclick: () => uploadProductImage(inp.image_url)},
          '🖼 上传图片（≤2MB png/jpeg/webp/gif）')),
      mk('price', '价格（元） *', ((v.price_cents ?? 0) / 100).toFixed(2), 'number',
        '单位：元，如 19.99'),
      mk('currency', '币种', v.currency || 'USD'),
      mk('stock', '库存 *', v.stock ?? 0, 'number'),
      mk('safety_stock', '安全库存', v.safety_stock ?? 5, 'number',
        '低于该值在列表中标记低库存'),
      mk('weight_g', '重量（克）', v.weight_g ?? 0, 'number'),
      field('商品分类', catSel),
      field('运费分区', zoneSel),
      field('收款渠道', providerSel,
        '实体商品走 Stripe；Waffo 税类白名单不含实体商品'),
      mk('waffo_product_id', 'Waffo 商品 ID', v.waffo_product_id || '', 'text',
        '仅 Waffo 渠道需要：在 Waffo Dashboard 创建一次性商品后填入 PROD_xxx'),
      el('h4', {style: 'margin:14px 0 2px'}, '合规与认证'),
      field('需要合规审查', complianceCb,
        '勾选后必须录入至少一张有效证书才能上架'),
      field('含锂电池', batteryCb, '含电池商品必须持有 UN38.3 运输鉴定报告'),
      // 证书是可增删的多行结构，包进 <label> 会让点击转发到第一个输入框
      el('div', {class: 'field'},
        el('span', {class: 'field-label'}, '证书'),
        certs,
        el('span', {class: 'field-hint'},
          '描述里出现 CE / FCC / UN38.3 等标志时，必须在此录入对应证书，否则保存会被拒绝')),
      field('上架销售', activeCb)), [
      el('button', {class: 'ghost', onclick: closeModal}, '取消'),
      el('button', {onclick: async () => {
        const body = {
          name: inp.name.value.trim(),
          description: inp.description.value.trim(),
          image_url: inp.image_url.value.trim(),
          price_cents: Math.round(parseFloat(inp.price.value || '0') * 100),
          currency: inp.currency.value.trim() || 'USD',
          stock: parseInt(inp.stock.value || '0', 10),
          safety_stock: parseInt(inp.safety_stock.value || '0', 10),
          weight_g: parseInt(inp.weight_g.value || '0', 10),
          category_id: catSel.value || '',
          zone_id: zoneSel.value || null,
          payment_provider: providerSel.value,
          waffo_product_id: inp.waffo_product_id.value.trim(),
          // PUT 是整体覆盖：不回传就等于清空，规格维度没有编辑入口，原样带回
          option_names: v.option_names || [],
          compliance_required: complianceCb.checked,
          battery: batteryCb.checked,
          certifications: certs.value(),
          active: activeCb.checked,
        };
        if (!body.name) { toast('请填写商品名称', 'error'); return; }
        try {
          await api(p ? `/platform/products/${p.id}` : '/platform/products',
            {method: p ? 'PUT' : 'POST', body: JSON.stringify(body)});
          closeModal();
          toast(p ? '商品已更新' : '商品已上架', 'success');
          renderProducts();
        } catch (e) { toast(e.message, 'error'); }
      }}, '保存'),
    ]);
  }

  /* 运费分区管理弹窗 */
  async function zonesDlg() {
    let zones = [];
    try { zones = (await api('/platform/shipping-zones')).zones || []; }
    catch (e) { toast(e.message, 'error'); return; }
    const list = el('div', {});
    const renderList = () => {
      list.innerHTML = '';
      if (!zones.length) list.appendChild(el('p', {class: 'dim'}, '暂无分区'));
      for (const z of zones) {
        list.appendChild(el('div', {style: 'display:flex;gap:8px;align-items:center;padding:6px 0;border-bottom:1px solid rgba(255,255,255,.06)'},
          el('b', {}, z.name),
          el('span', {class: 'dim'}, `${(z.countries || []).join(', ')} · 首件 ${money(z.base_fee_cents)} · 加件 ${money(z.addl_item_fee_cents)}` +
            (z.per_kg_fee_cents
              ? ` · 计重 ${money(z.per_kg_fee_cents)}/kg（免 ${z.free_weight_g || 0}g）`
              : '') +
            ` · ${z.service_level === 'tracked_standard' ? 'Tracked standard' : 'Tracked'} · ETA ${z.eta_min_business_days || 0}-${z.eta_max_business_days || 0} business days` +
            (z.free_shipping_threshold_cents
              ? ` · 满 ${money(z.free_shipping_threshold_cents)} 免邮` +
                (z.free_shipping_max_weight_g ? `（≤${z.free_shipping_max_weight_g}g）` : '')
              : '')),
          el('span', {class: 'spacer'}),
          el('button', {class: 'mini ghost', onclick: () => zoneForm(z)}, '编辑'),
          el('button', {class: 'mini danger', onclick: async () => {
            if (!await confirmDlg(`删除分区「${z.name}」？被商品引用时将拒绝删除。`)) return;
            try {
              await api(`/platform/shipping-zones/${z.id}`, {method: 'DELETE'});
              toast('分区已删除', 'success');
              zonesDlg();
            } catch (e) { toast(e.message, 'error'); }
          }}, '删除')));
      }
    };
    renderList();
    openModal('运费分区', el('div', {}, list,
      el('div', {class: 'toolbar', style: 'margin-top:12px'},
        el('button', {class: 'mini', onclick: () => zoneForm(null)}, '+ 新增分区'))), [
      el('button', {class: 'ghost', onclick: closeModal}, '关闭'),
    ]);
  }

  function zoneForm(z) {
    const v = z || {};
    const name = el('input', {type: 'text', value: v.name || ''});
    const countries = el('input', {type: 'text',
      value: (v.countries || []).join(', '), placeholder: 'US, CA, MX'});
    const base = el('input', {type: 'number',
      value: String((v.base_fee_cents ?? 0) / 100)});
    const addl = el('input', {type: 'number',
      value: String((v.addl_item_fee_cents ?? 0) / 100)});
    const perKg = el('input', {type: 'number', step: '0.01',
      value: String((v.per_kg_fee_cents ?? 0) / 100)});
    const freeG = el('input', {type: 'number',
      value: String(v.free_weight_g ?? 0)});
    const freeThreshold = el('input', {type: 'number',
      value: String((v.free_shipping_threshold_cents ?? 0) / 100)});
    const freeMaxWeight = el('input', {type: 'number',
      value: String(v.free_shipping_max_weight_g ?? 0)});
    const handling = el('input', {type: 'number', min: '0',
      value: String(v.handling_business_days ?? v.processing_business_days ?? 0)});
    const transitMin = el('input', {type: 'number', min: '0',
      value: String(v.transit_min_business_days ?? 0)});
    const transitMax = el('input', {type: 'number', min: '0',
      value: String(v.transit_max_business_days ?? 0)});
    openModal(z ? `编辑分区 — ${z.name}` : '新增运费分区', el('div', {class: 'form'},
      field('分区名称 *', name),
      field('国家代码列表 *', countries, '逗号分隔的 ISO 二字码，如 US, CA'),
      field('首件运费（元）', base),
      field('加件运费（元/件）', addl),
      field('计重费率（元/千克）', perKg,
        '0 表示不计重；超出免重部分按商品重量加收'),
      field('免重克数', freeG, '该重量以内不收计重费'),
      field('满额免邮门槛（元）', freeThreshold, '0 表示不启用'),
      field('满额免邮最大重量（克）', freeMaxWeight, '0 表示不限制重量'),
      field('处理时效（工作日）', handling),
      field('运输时效最短（工作日）', transitMin),
      field('运输时效最长（工作日）', transitMax, '买家看到的 ETA 为处理 + 运输')), [
      el('button', {class: 'ghost', onclick: zonesDlg}, '返回'),
      el('button', {onclick: async () => {
        const body = {
          name: name.value.trim(),
          countries: countries.value.split(',').map(s => s.trim().toUpperCase())
            .filter(Boolean),
          base_fee_cents: Math.round(parseFloat(base.value || '0') * 100),
          addl_item_fee_cents: Math.round(parseFloat(addl.value || '0') * 100),
          per_kg_fee_cents: Math.round(parseFloat(perKg.value || '0') * 100),
          free_weight_g: parseInt(freeG.value || '0', 10) || 0,
          free_shipping_threshold_cents: Math.round(parseFloat(freeThreshold.value || '0') * 100),
          free_shipping_max_weight_g: parseInt(freeMaxWeight.value || '0', 10) || 0,
          handling_business_days: parseInt(handling.value || '0', 10) || 0,
          transit_min_business_days: parseInt(transitMin.value || '0', 10) || 0,
          transit_max_business_days: parseInt(transitMax.value || '0', 10) || 0,
        };
        if (!body.name || !body.countries.length) {
          toast('请填写分区名称与国家列表', 'error');
          return;
        }
        try {
          await api(z ? `/platform/shipping-zones/${z.id}` : '/platform/shipping-zones',
            {method: z ? 'PUT' : 'POST', body: JSON.stringify(body)});
          toast('分区已保存', 'success');
          zonesDlg();
        } catch (e) { toast(e.message, 'error'); }
      }}, '保存'),
    ]);
  }

  /* ---------- 跨境商城：商品规格（SKU） ---------- */
  async function variantsDlg(product) {
    let rows = [];
    try {
      rows = (await api(`/platform/products/${product.id}/variants`)).variants || [];
    } catch (e) { toast(e.message, 'error'); return; }
    const list = el('div', {});
    if (!rows.length) {
      list.appendChild(el('p', {class: 'dim'},
        '暂无规格。建了规格后，库存与价格由规格决定，商品主档的库存不再参与扣减。'));
    }
    for (const v of rows) {
      const opts = Object.entries(v.options || {})
        .map(([k, val]) => `${k}: ${val}`).join(' / ') || '—';
      list.appendChild(el('div', {style: 'display:flex;gap:8px;align-items:center;' +
        'padding:6px 0;border-bottom:1px solid rgba(255,255,255,.06)'},
        el('code', {}, v.sku),
        el('span', {class: 'dim', style: 'flex:1'}, opts),
        el('span', {class: 'dim'},
          v.price_cents ? money(v.price_cents) : '随主档'),
        el('span', {class: v.stock ? 'badge' : 'badge failed'}, `库存 ${v.stock}`),
        v.active ? null : el('span', {class: 'badge failed'}, '已停用'),
        el('button', {class: 'mini ghost',
          onclick: () => variantForm(product, v)}, '编辑'),
        el('button', {class: 'mini danger', onclick: async () => {
          if (!await confirmDlg(`删除规格「${v.sku}」？有未完结订单时会被拒绝。`)) return;
          try {
            await api(`/platform/variants/${v.id}`, {method: 'DELETE'});
            toast('规格已删除', 'success');
            variantsDlg(product);
          } catch (e) { toast(e.message, 'error'); }
        }}, '删除')));
    }
    openModal(`规格管理 — ${product.name}`, el('div', {}, list,
      el('p', {class: 'dim', style: 'margin-top:10px;font-size:12px'},
        '价格 / 重量填 0 表示继承商品主档，避免同款重复维护。'),
      el('div', {class: 'toolbar', style: 'margin-top:8px'},
        el('button', {class: 'mini',
          onclick: () => variantForm(product, null)}, '+ 新增规格'))), [
      el('button', {class: 'ghost', onclick: closeModal}, '关闭'),
    ]);
  }

  function variantForm(product, v) {
    const cur = v || {};
    const sku = el('input', {type: 'text', value: cur.sku || ''});
    const opts = el('input', {type: 'text',
      value: Object.entries(cur.options || {})
        .map(([k, val]) => `${k}=${val}`).join(', '),
      placeholder: 'Size=M, Color=Black'});
    const price = el('input', {type: 'number', step: '0.01',
      value: String((cur.price_cents ?? 0) / 100)});
    const stock = el('input', {type: 'number', value: String(cur.stock ?? 0)});
    const weight = el('input', {type: 'number', value: String(cur.weight_g ?? 0)});
    const sort = el('input', {type: 'number', value: String(cur.sort_order ?? 0)});
    const active = el('input', {type: 'checkbox', checked: cur.active !== false});
    openModal(v ? `编辑规格 — ${v.sku}` : '新增规格', el('div', {class: 'form'},
      field('SKU *', sku, '租户内唯一'),
      field('规格组合 *', opts, '形如 Size=M, Color=Black'),
      field('规格价（元）', price, '0 = 继承商品主档价'),
      field('库存', stock),
      field('重量（克）', weight, '0 = 继承商品主档重量'),
      field('排序', sort),
      field('启用', active)), [
      el('button', {class: 'ghost',
        onclick: () => variantsDlg(product)}, '返回'),
      el('button', {onclick: async () => {
        const options = {};
        for (const pair of opts.value.split(',')) {
          const [k, ...rest] = pair.split('=');
          if (k && k.trim() && rest.length) {
            options[k.trim()] = rest.join('=').trim();
          }
        }
        if (!sku.value.trim() || !Object.keys(options).length) {
          toast('请填写 SKU 与规格组合', 'error'); return;
        }
        const body = {
          sku: sku.value.trim(), options,
          price_cents: Math.round(parseFloat(price.value || '0') * 100),
          stock: parseInt(stock.value || '0', 10) || 0,
          weight_g: parseInt(weight.value || '0', 10) || 0,
          sort_order: parseInt(sort.value || '0', 10) || 0,
          active: active.checked,
        };
        try {
          await api(v ? `/platform/variants/${v.id}`
                      : `/platform/products/${product.id}/variants`,
            {method: v ? 'PUT' : 'POST', body: JSON.stringify(body)});
          toast('规格已保存', 'success');
          variantsDlg(product);
        } catch (e) { toast(e.message, 'error'); }
      }}, '保存'),
    ]);
  }

  /* ---------- 跨境商城：商品分类 ---------- */
  async function categoriesDlg() {
    let rows = [];
    try { rows = (await api('/platform/categories')).categories || []; }
    catch (e) { toast(e.message, 'error'); return; }
    const nameOf = id => rows.find(c => c.id === id)?.name || '';
    const list = el('div', {});
    if (!rows.length) list.appendChild(el('p', {class: 'dim'}, '暂无分类'));
    for (const c of rows) {
      list.appendChild(el('div', {style: 'display:flex;gap:8px;align-items:center;' +
        'padding:6px 0;border-bottom:1px solid rgba(255,255,255,.06)'},
        el('b', {}, (c.parent_id ? '· ' : '') + c.name),
        el('code', {class: 'dim'}, c.slug),
        el('span', {class: 'dim', style: 'flex:1'},
          c.parent_id ? `属于 ${nameOf(c.parent_id)}` : (c.description || '')),
        c.active ? null : el('span', {class: 'badge failed'}, '已停用'),
        el('button', {class: 'mini ghost',
          onclick: () => categoryForm(rows, c)}, '编辑'),
        el('button', {class: 'mini danger', onclick: async () => {
          if (!await confirmDlg(`删除分类「${c.name}」？其下商品会解绑但不会被删除。`)) return;
          try {
            await api(`/platform/categories/${c.id}`, {method: 'DELETE'});
            toast('分类已删除', 'success');
            categoriesDlg();
          } catch (e) { toast(e.message, 'error'); }
        }}, '删除')));
    }
    openModal('商品分类', el('div', {}, list,
      el('div', {class: 'toolbar', style: 'margin-top:10px'},
        el('button', {class: 'mini',
          onclick: () => categoryForm(rows, null)}, '+ 新增分类'))), [
      el('button', {class: 'ghost', onclick: closeModal}, '关闭'),
    ]);
  }

  function categoryForm(all, c) {
    const cur = c || {};
    const slug = el('input', {type: 'text', value: cur.slug || '',
      placeholder: 'apparel'});
    const name = el('input', {type: 'text', value: cur.name || ''});
    const desc = el('input', {type: 'text', value: cur.description || ''});
    // 只有一级分类能当父级（系统仅支持两层）
    const tops = all.filter(x => !x.parent_id && x.id !== cur.id);
    const parent = el('select', {},
      el('option', {value: ''}, '（一级分类）'),
      ...tops.map(x => el('option',
        {value: x.id, selected: x.id === cur.parent_id}, x.name)));
    const sort = el('input', {type: 'number', value: String(cur.sort_order ?? 0)});
    const active = el('input', {type: 'checkbox', checked: cur.active !== false});
    openModal(c ? `编辑分类 — ${c.name}` : '新增分类', el('div', {class: 'form'},
      field('标识 slug *', slug, '用于 URL，租户内唯一'),
      field('名称 *', name),
      field('描述', desc),
      field('上级分类', parent, '仅支持两层'),
      field('排序', sort),
      field('启用', active)), [
      el('button', {class: 'ghost', onclick: categoriesDlg}, '返回'),
      el('button', {onclick: async () => {
        if (!slug.value.trim() || !name.value.trim()) {
          toast('请填写 slug 与名称', 'error'); return;
        }
        const body = {slug: slug.value.trim(), name: name.value.trim(),
          description: desc.value.trim(), parent_id: parent.value,
          sort_order: parseInt(sort.value || '0', 10) || 0,
          active: active.checked};
        try {
          await api(c ? `/platform/categories/${c.id}` : '/platform/categories',
            {method: c ? 'PUT' : 'POST', body: JSON.stringify(body)});
          toast('分类已保存', 'success');
          categoriesDlg();
        } catch (e) { toast(e.message, 'error'); }
      }}, '保存'),
    ]);
  }

  /* ---------- 跨境商城：评价审核 ---------- */
  let reviewFilter = 'pending';

  async function reviewsDlg() {
    let rows = [];
    try {
      rows = (await api('/platform/reviews' +
        (reviewFilter ? `?status=${reviewFilter}` : ''))).reviews || [];
    } catch (e) { toast(e.message, 'error'); return; }
    const tabs = el('div', {class: 'toolbar', style: 'gap:6px'},
      ...[['pending', '待审核'], ['published', '已发布'],
          ['rejected', '已拒绝'], ['', '全部']].map(([v, label]) =>
        el('button', {class: 'mini' + (reviewFilter === v ? '' : ' ghost'),
          onclick: () => { reviewFilter = v; closeModal(); reviewsDlg(); }},
          label)));
    const list = el('div', {});
    if (!rows.length) list.appendChild(el('p', {class: 'dim'}, '暂无评价'));
    for (const r of rows) {
      const reply = el('input', {type: 'text', value: r.reply || '',
        placeholder: '商家回复（可选）', style: 'flex:1'});
      list.appendChild(el('div', {
        style: 'padding:8px 0;border-bottom:1px solid rgba(255,255,255,.06)'},
        el('div', {style: 'display:flex;gap:8px;align-items:center'},
          el('b', {}, '★'.repeat(r.rating) + '☆'.repeat(5 - r.rating)),
          el('span', {class: 'dim'},
            `${r.product_name}${r.variant_sku ? ' · ' + r.variant_sku : ''}`),
          el('span', {class: 'spacer', style: 'flex:1'}),
          el('span', {class: 'dim'}, r.buyer_email),
          el('span', {class: 'badge'}, r.status)),
        r.title ? el('div', {}, el('b', {}, r.title)) : null,
        r.body ? el('p', {class: 'dim', style: 'margin:4px 0'}, r.body) : null,
        el('div', {style: 'display:flex;gap:6px;align-items:center;margin-top:6px'},
          reply,
          el('button', {class: 'mini', onclick: () =>
            moderateReview(r.id, 'published', reply.value)}, '发布'),
          el('button', {class: 'mini ghost', onclick: () =>
            moderateReview(r.id, 'rejected', reply.value)}, '拒绝'),
          el('button', {class: 'mini danger', onclick: async () => {
            if (!await confirmDlg('删除这条评价？')) return;
            try {
              await api(`/platform/reviews/${r.id}`, {method: 'DELETE'});
              toast('评价已删除', 'success');
              closeModal(); reviewsDlg();
            } catch (e) { toast(e.message, 'error'); }
          }}, '删除'))));
    }
    openModal('评价审核', el('div', {}, tabs, list), [
      el('button', {class: 'ghost', onclick: closeModal}, '关闭'),
    ]);
  }

  async function moderateReview(id, status, reply) {
    try {
      await api(`/platform/reviews/${id}/moderate`, {method: 'POST',
        body: JSON.stringify({status, reply: reply || ''})});
      toast(status === 'published' ? '评价已发布' : '评价已拒绝', 'success');
      closeModal(); reviewsDlg();
    } catch (e) { toast(e.message, 'error'); }
  }

  /* ---------- 客服工单台 ---------- */
  const TICKET_ZH = {open: '待回复', pending_customer: '等客户',
                     resolved: '已解决', closed: '已关闭'};
  const PRIO_ZH = {low: '低', normal: '普通', high: '高', urgent: '紧急'};
  let ticketFilter = 'open';
  let ticketSort = 'priority';
  let ticketOffset = 0;
  const TICKET_PAGE = 20;

  /* 客服工作台：工单以前只是「商品管理」工具条里的一个弹窗，客服要处理队列
     得先绕进商品页。这里升级为一级视图——状态筛选 + 队列排序 + 分页。 */
  async function renderSupport() {
    const c = $('supportContent');
    c.innerHTML = '';
    const tabs = [['open', '待回复'], ['pending_customer', '等客户'],
                  ['resolved', '已解决'], ['closed', '已关闭'], ['', '全部']]
      .map(([v, label]) => el('button', {
        class: 'mini' + (ticketFilter === v ? '' : ' ghost'),
        onclick: () => { ticketFilter = v; ticketOffset = 0; renderSupport(); }},
        label));
    const sortSel = el('select', {onchange: () => {
      ticketSort = sortSel.value; ticketOffset = 0; renderSupport();
    }},
      el('option', {value: 'priority', selected: ticketSort === 'priority'},
        '队列序（活跃 → 优先级 → 最后回复）'),
      el('option', {value: 'recent', selected: ticketSort === 'recent'},
        '最后回复时间'));
    c.appendChild(el('div', {class: 'toolbar', style: 'flex-wrap:wrap'},
      el('h3', {}, '💬 客服工单台'), ...tabs, sortSel,
      el('span', {class: 'spacer'}),
      el('button', {class: 'mini ghost', onclick: renderSupport}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);
    holder.appendChild(dataTable({columns: [], rows: null}));

    let data;
    try {
      data = await api('/support/tickets?' + new URLSearchParams({
        limit: TICKET_PAGE, offset: ticketOffset, sort: ticketSort,
        ...(ticketFilter ? {status: ticketFilter} : {})}));
    } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); return; }

    holder.innerHTML = '';
    holder.appendChild(dataTable({
      empty: ticketFilter ? '该状态下暂无工单' : '暂无工单',
      columns: [
        {key: 'subject', label: '主题', render: tk => el('span', {},
          el('b', {}, tk.subject),
          tk.is_guest ? el('span', {class: 'badge'}, ' 访客') : null)},
        {key: 'status', label: '状态', render: tk =>
          el('span', {class: 'badge'}, TICKET_ZH[tk.status] || tk.status)},
        {key: 'priority', label: '优先级', render: tk =>
          el('span', {class: tk.priority === 'urgent' ? 'badge failed' : 'badge'},
            PRIO_ZH[tk.priority] || tk.priority)},
        {key: 'sla_due_at', label: 'SLA', render: tk => {
          if (!tk.sla_due_at) return '—';
          const label = tk.sla_breached ? '已超时'
            : (tk.first_reply_at ? '已首响' : fmtTime(tk.sla_due_at));
          return el('span', {
            class: tk.sla_breached ? 'badge failed' : 'dim',
            title: `截止 ${tk.sla_due_at} · 时区 ${tk.timezone || 'UTC'}`},
            label);
        }},
        {key: 'assignee_id', label: '负责人', render: tk =>
          tk.assignee_id ? el('code', {}, tk.assignee_id.slice(0, 8)) : '未分派'},
        {key: 'order_no', label: '关联订单', render: tk =>
          tk.order_no ? el('code', {}, tk.order_no) : '—'},
        {key: 'message_count', label: '消息', render: tk => `${tk.message_count} 条`},
        {key: 'last_reply_at', label: '最后回复',
         render: tk => fmtTime(tk.last_reply_at)},
        {key: '_act', label: '操作', sortable: false, render: tk =>
          el('button', {class: 'mini', onclick: () => ticketThread(tk.id)}, '处理')},
      ],
      rows: data.tickets,
    }));

    const from = data.total ? ticketOffset + 1 : 0;
    holder.appendChild(el('div', {class: 'toolbar', style: 'margin-top:8px'},
      el('span', {class: 'dim'},
        `第 ${from}–${ticketOffset + data.tickets.length} 条 / 共 ${data.total} 条`),
      el('span', {class: 'spacer'}),
      el('button', {class: 'mini ghost', disabled: ticketOffset === 0,
        onclick: () => {
          ticketOffset = Math.max(0, ticketOffset - TICKET_PAGE);
          renderSupport();
        }}, '← 上一页'),
      el('button', {class: 'mini ghost',
        disabled: ticketOffset + data.tickets.length >= data.total,
        onclick: () => { ticketOffset += TICKET_PAGE; renderSupport(); }},
        '下一页 →')));
  }

  async function ticketThread(id) {
    let tk;
    try { tk = await api(`/support/tickets/${id}`); }
    catch (e) { toast(e.message, 'error'); return; }
    const reply = el('textarea', {rows: '4', placeholder: '回复客户…'});
    const tplSel = el('select', {},
      el('option', {value: ''}, '插入话术模板…'));
    try {
      const tpls = (await api('/support/templates?locale=en')).templates || [];
      for (const t of tpls) {
        tplSel.appendChild(el('option', {value: t.id},
          `[${t.category}] ${t.title}`));
        tplSel._map = tplSel._map || {};
        tplSel._map[t.id] = t.body;
      }
    } catch (_) { /* 非平台客服看不到模板，忽略 */ }
    tplSel.onchange = () => {
      const body = (tplSel._map || {})[tplSel.value];
      if (body) reply.value = body;
      tplSel.value = '';
    };
    const box = el('div', {style: 'max-height:44vh;overflow:auto'});
    for (const m of tk.messages || []) {
      const agent = m.author_kind === 'agent';
      box.appendChild(el('div', {
        style: 'padding:8px 0;border-bottom:1px solid rgba(255,255,255,.06)'},
        el('div', {style: 'display:flex;gap:8px;align-items:center'},
          el('strong', {}, agent ? (m.author_name || '客服') : '客户'),
          el('span', {class: 'spacer', style: 'flex:1'}),
          el('span', {class: 'dim'}, fmtTime(m.created_at))),
        el('p', {style: 'margin:4px 0;white-space:pre-wrap'}, m.body)));
    }
    // 挂载后滚到底部，直接停在最新消息
    requestAnimationFrame(() => { box.scrollTop = box.scrollHeight; });

    const act = async (status) => {
      try {
        await api(`/support/tickets/${tk.id}/status`, {method: 'POST',
          body: JSON.stringify({status})});
        toast('已更新', 'success'); closeModal(); renderSupport();
      } catch (e) { toast(e.message, 'error'); }
    };
    const actions = [
      el('button', {class: 'ghost', onclick: () => {
        closeModal(); renderSupport();
      }}, '返回'),
    ];
    if (!tk.assignee_id) {
      actions.push(el('button', {class: 'ghost', onclick: async () => {
        try {
          await api(`/support/tickets/${tk.id}/assign`, {method: 'POST',
            body: JSON.stringify({})});
          toast('已认领', 'success'); closeModal(); ticketThread(tk.id);
        } catch (e) { toast(e.message, 'error'); }
      }}, '认领给我'));
    }
    if (tk.status === 'closed') {
      actions.push(el('button', {onclick: () => act('open')}, '重开'));
    } else {
      actions.push(el('button', {class: 'ghost', onclick: () => act('resolved')},
        '标记已解决'));
      actions.push(el('button', {class: 'ghost', onclick: () => act('closed')},
        '关闭工单'));
      actions.push(el('button', {onclick: async () => {
        if (!reply.value.trim()) return;
        try {
          await api(`/support/tickets/${tk.id}/messages`, {method: 'POST',
            body: JSON.stringify({body: reply.value.trim()})});
          toast('已回复', 'success'); closeModal(); ticketThread(tk.id);
        } catch (e) { toast(e.message, 'error'); }
      }}, '回复'));
    }

    const slaLabel = tk.sla_breached ? 'SLA 已超时'
      : (tk.first_reply_at ? '已首响'
        : (tk.sla_due_at ? `SLA 截止 ${fmtTime(tk.sla_due_at)}` : ''));
    openModal(tk.subject, el('div', {},
      el('div', {class: 'toolbar', style: 'margin-bottom:6px;flex-wrap:wrap'},
        el('span', {class: 'badge'}, TICKET_ZH[tk.status] || tk.status),
        tk.order_no ? el('code', {}, `订单 ${tk.order_no}`) : null,
        tk.is_guest ? el('span', {class: 'badge'}, '访客工单') : null,
        el('span', {class: tk.sla_breached ? 'badge failed' : 'dim'},
          `${slaLabel} · ${tk.timezone || 'UTC'}`)),
      box,
      // 关单后仍摆着输入框会让客服以为回复能发出去
      tk.status === 'closed'
        ? el('p', {class: 'dim'}, '工单已关闭，重开后才能继续回复。')
        : el('div', {class: 'form'}, tplSel, field('回复', reply))),
      actions);
  }

  /* ---------- 跨境商城：退货管理（RMA） ---------- */
  const RMA_ZH = {requested: '待审核', approved: '已批准待寄回',
                  shipped: '买家已寄回', received: '已收货',
                  refunded: '已退款', rejected: '已拒绝', cancelled: '已取消'};
  let returnFilter = 'requested';

  async function returnsDlg() {
    let rows = [];
    try {
      rows = (await api('/platform/returns' +
        (returnFilter ? `?status=${returnFilter}` : ''))).returns || [];
    } catch (e) { toast(e.message, 'error'); return; }
    const tabs = el('div', {class: 'toolbar', style: 'gap:6px;flex-wrap:wrap'},
      ...[['requested', '待审核'], ['approved', '待寄回'],
          ['shipped', '在途'], ['received', '待退款'],
          ['refunded', '已完成'], ['', '全部']].map(([v, label]) =>
        el('button', {class: 'mini' + (returnFilter === v ? '' : ' ghost'),
          onclick: () => { returnFilter = v; closeModal(); returnsDlg(); }},
          label)));
    const list = el('div', {});
    if (!rows.length) list.appendChild(el('p', {class: 'dim'}, '暂无退货单'));
    for (const r of rows) {
      list.appendChild(el('div', {
        style: 'padding:8px 0;border-bottom:1px solid rgba(255,255,255,.06)'},
        el('div', {style: 'display:flex;gap:8px;align-items:center;flex-wrap:wrap'},
          el('code', {}, r.rma_no),
          el('span', {class: 'badge'}, RMA_ZH[r.status] || r.status),
          el('span', {class: 'dim'}, r.order_no),
          el('span', {class: 'spacer', style: 'flex:1'}),
          el('span', {class: 'dim'}, r.buyer_email),
          el('span', {class: 'dim'}, `退款 ${money(r.refund_amount_cents)}`)),
        el('p', {class: 'dim', style: 'margin:4px 0'},
          (r.items || []).map(i => `${i.product_name} ×${i.qty}`).join(' · ')),
        r.reason ? el('p', {class: 'dim'}, `理由：${r.reason}`) : null,
        r.tracking_no
          ? el('p', {class: 'dim'}, `回寄：${r.carrier} · ${r.tracking_no}`)
          : null,
        el('div', {class: 'toolbar', style: 'margin-top:6px'},
          r.status === 'requested'
            ? el('button', {class: 'mini',
                onclick: () => approveReturnForm(r)}, '批准并下发退货地址')
            : null,
          r.status === 'requested'
            ? el('button', {class: 'mini ghost', onclick: async () => {
                const note = await promptDlg(`拒绝退货 ${r.rma_no} 的理由：`);
                if (note === null) return;
                await rmaAction(r.id, 'reject', {note});
              }}, '拒绝') : null,
          r.status === 'shipped'
            ? el('button', {class: 'mini', onclick: async () => {
                if (!await confirmDlg(
                  `确认已收到 ${r.rma_no} 的退货？${r.restock ? '库存将回补。' : '（不回补库存）'}`)) return;
                await rmaAction(r.id, 'receive');
              }}, '确认收货') : null,
          r.status === 'received'
            ? el('button', {class: 'mini danger', onclick: async () => {
                if (!await confirmDlg(
                  `对 ${r.rma_no} 执行退款 ${money(r.refund_amount_cents)}？`)) return;
                await rmaAction(r.id, 'refund');
              }}, '执行退款') : null)));
    }
    openModal('退货管理', el('div', {}, tabs, list,
      el('p', {class: 'dim', style: 'margin-top:10px;font-size:12px'},
        '库存在「确认收货」时回补，不在退款时回补——避免钱退了货没回来却先加库存。')), [
      el('button', {class: 'ghost', onclick: closeModal}, '关闭'),
    ]);
  }

  async function rmaAction(id, action, body) {
    try {
      await api(`/platform/returns/${id}/${action}`, {method: 'POST',
        body: body ? JSON.stringify(body) : undefined});
      toast('已处理', 'success');
      closeModal(); returnsDlg();
    } catch (e) { toast(e.message, 'error'); }
  }

  function approveReturnForm(r) {
    const mk = (ph, v = '') => el('input', {type: 'text', value: v,
      placeholder: ph});
    const name = mk('收件人 / 仓库名');
    const line1 = mk('街道门牌');
    const city = mk('城市');
    const state = mk('州 / 省');
    const zip = mk('邮编');
    const country = el('input', {type: 'text', maxlength: 2,
      placeholder: 'US'});
    const amount = el('input', {type: 'number', step: '0.01',
      value: String((r.refund_amount_cents || 0) / 100)});
    const restock = el('input', {type: 'checkbox', checked: r.restock !== false});
    const note = mk('备注（可选）');
    openModal(`批准退货 — ${r.rma_no}`, el('div', {class: 'form'},
      el('p', {class: 'dim'}, '退货地址会展示给买家，必须填写，否则买家不知道往哪寄。'),
      field('收件人 *', name),
      field('地址 *', line1),
      field('城市 *', city),
      field('州 / 省', state),
      field('邮编', zip),
      field('国家代码 *', country),
      field('收货后退款金额（元）', amount),
      field('收货后回补库存', restock, '残损件退回可不勾选'),
      field('备注', note)), [
      el('button', {class: 'ghost', onclick: returnsDlg}, '返回'),
      el('button', {onclick: async () => {
        if (!name.value.trim() || !line1.value.trim() ||
            !city.value.trim() || !country.value.trim()) {
          toast('请填写完整退货地址', 'error'); return;
        }
        await rmaAction(r.id, 'approve', {
          return_address: {name: name.value.trim(), line1: line1.value.trim(),
            city: city.value.trim(), state: state.value.trim(),
            zip: zip.value.trim(),
            country: country.value.trim().toUpperCase()},
          refund_amount_cents: Math.round(parseFloat(amount.value || '0') * 100),
          restock: restock.checked, note: note.value.trim()});
      }}, '批准'),
    ]);
  }

  /* ---------- 跨境商城：税费与关税 ---------- */
  const pct = bps => `${(bps / 100).toFixed(2)}%`;

  async function taxRulesDlg() {
    let rules = [];
    try { rules = (await api('/platform/tax-rules')).tax_rules || []; }
    catch (e) { toast(e.message, 'error'); return; }
    const list = el('div', {});
    if (!rules.length) {
      list.appendChild(el('p', {class: 'dim'},
        '暂无税规。未配置的目的国不计税，跨境合规请至少配置一条兜底规则。'));
    }
    for (const r of rules) {
      list.appendChild(el('div', {style: 'display:flex;gap:8px;align-items:center;' +
        'padding:6px 0;border-bottom:1px solid rgba(255,255,255,.06)'},
        el('b', {}, r.country || '兜底'),
        el('span', {class: 'badge ' + (r.incoterm === 'DDP' ? 'paid' : 'pending_payment')},
          r.incoterm),
        el('span', {class: 'dim', style: 'flex:1'},
          `${r.name || r.kind} · 税率 ${pct(r.rate_bps)}` +
          (r.duty_rate_bps ? ` · 关税 ${pct(r.duty_rate_bps)}` : '') +
          (r.de_minimis_cents ? ` · 起征 ${money(r.de_minimis_cents)}` : '') +
          (r.price_includes_tax ? ' · 标价含税' : '')),
        r.active ? null : el('span', {class: 'badge failed'}, '已停用'),
        el('button', {class: 'mini ghost', onclick: () => taxRuleForm(r)}, '编辑'),
        el('button', {class: 'mini danger', onclick: async () => {
          if (!await confirmDlg(`删除「${r.country || '兜底'}」税规？`)) return;
          try {
            await api(`/platform/tax-rules/${r.id}`, {method: 'DELETE'});
            toast('税规已删除', 'success');
            taxRulesDlg();
          } catch (e) { toast(e.message, 'error'); }
        }}, '删除')));
    }
    openModal('税费与关税', el('div', {}, list,
      el('p', {class: 'dim', style: 'margin-top:10px;font-size:12px'},
        'DDP = 结算时代收税费并申报，买家收货无需再付；' +
        'DDU = 不代收，承运商派送时向买家收取（仅作预估展示）。'),
      el('div', {class: 'toolbar', style: 'margin-top:8px'},
        el('button', {class: 'mini', onclick: () => taxRuleForm(null)},
          '+ 新增税规'))), [
      el('button', {class: 'ghost', onclick: closeModal}, '关闭'),
    ]);
  }

  function taxRuleForm(r) {
    const v = r || {};
    const country = el('input', {type: 'text', maxlength: 2,
      value: v.country || '', placeholder: '留空 = 兜底规则'});
    const name = el('input', {type: 'text', value: v.name || ''});
    const kind = el('select', {}, ...['vat', 'gst', 'sales_tax'].map(k =>
      el('option', {value: k, selected: (v.kind || 'vat') === k}, k)));
    const rate = el('input', {type: 'number', step: '0.01',
      value: String((v.rate_bps ?? 0) / 100)});
    const duty = el('input', {type: 'number', step: '0.01',
      value: String((v.duty_rate_bps ?? 0) / 100)});
    const deMin = el('input', {type: 'number', step: '0.01',
      value: String((v.de_minimis_cents ?? 0) / 100)});
    const waives = el('input', {type: 'checkbox',
      checked: !!v.de_minimis_waives_tax});
    const incoterm = el('select', {}, ...['DDP', 'DDU'].map(k =>
      el('option', {value: k, selected: (v.incoterm || 'DDP') === k}, k)));
    const inclusive = el('input', {type: 'checkbox',
      checked: !!v.price_includes_tax});
    const shipTax = el('input', {type: 'checkbox',
      checked: v.shipping_taxable !== false});
    const taxId = el('input', {type: 'text', value: v.tax_id || ''});
    const active = el('input', {type: 'checkbox', checked: v.active !== false});

    openModal(r ? `编辑税规 — ${r.country || '兜底'}` : '新增税规',
      el('div', {class: 'form'},
        field('目的国代码', country, 'ISO 二字码；留空作为未单独配置国家的兜底'),
        field('规则名称', name),
        field('税种', kind),
        field('税率（%）', rate),
        field('关税率（%）', duty, '按商品申报价值计，不含运费'),
        field('起征点（元）', deMin, '商品价值不超过该金额时免征关税'),
        field('起征点同时免税', waives, '美国式：低于起征额连进口税一并免；欧盟不免'),
        field('贸易术语', incoterm, 'DDP 代收并申报；DDU 由买家收货时付给承运商'),
        field('标价已含税', inclusive, '欧盟 B2C 法定含税标价；勾选后税额从价内倒推'),
        field('运费计税', shipTax),
        field('税务登记号', taxId, 'IOSS / VAT 号，用于申报与发票'),
        field('启用', active)), [
      el('button', {class: 'ghost', onclick: taxRulesDlg}, '返回'),
      el('button', {onclick: async () => {
        const body = {
          country: country.value.trim().toUpperCase(),
          name: name.value.trim(), kind: kind.value,
          rate_bps: Math.round(parseFloat(rate.value || '0') * 100),
          duty_rate_bps: Math.round(parseFloat(duty.value || '0') * 100),
          de_minimis_cents: Math.round(parseFloat(deMin.value || '0') * 100),
          de_minimis_waives_tax: waives.checked,
          incoterm: incoterm.value,
          price_includes_tax: inclusive.checked,
          shipping_taxable: shipTax.checked,
          tax_id: taxId.value.trim(),
          active: active.checked,
        };
        try {
          await api(r ? `/platform/tax-rules/${r.id}` : '/platform/tax-rules',
            {method: r ? 'PUT' : 'POST', body: JSON.stringify(body)});
          toast('税规已保存', 'success');
          taxRulesDlg();
        } catch (e) { toast(e.message, 'error'); }
      }}, '保存'),
    ]);
  }

  /* ---------- 跨境商城：订单与发货 ---------- */
  let shopStatus = '';
  let shopQuery = '';

  async function exportOrdersCsv() {
    try {
      const r = await fetch(API_BASE + '/v1/platform/orders/export.csv',
        {headers: {'Authorization': 'Bearer ' + S.token}});
      if (!r.ok) throw new Error('导出失败：' + r.status);
      const blob = await r.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'orders_export.csv';
      a.click();
      URL.revokeObjectURL(a.href);
      toast('订单已导出', 'success');
    } catch (e) { toast(e.message, 'error'); }
  }

  async function renderShopOrders() {
    const c = $('shopOrdersContent');
    c.innerHTML = '';
    const sSel = el('select', {onchange: () => { shopStatus = sSel.value; refresh(); }},
      ...['', 'pending_payment', 'paid', 'partially_shipped', 'shipped',
          'delivered', 'cancelled', 'partially_refunded', 'refunded']
        .map(s => el('option', {value: s, selected: s === shopStatus}, s || '全部状态')));
    const qInp = el('input', {type: 'text', placeholder: '搜订单号 / 买家邮箱',
                              value: shopQuery, style: 'width:200px',
                              onkeydown: e => { if (e.key === 'Enter') { shopQuery = qInp.value.trim(); refresh(); } }});
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '📦 商城订单'), sSel, qInp,
      el('button', {class: 'mini ghost', onclick: () => { shopQuery = qInp.value.trim(); refresh(); }}, '🔍 搜索'),
      el('button', {class: 'mini ghost', onclick: exportOrdersCsv}, '⬇ 导出 CSV'),
      el('button', {class: 'mini ghost', onclick: refresh}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);

    async function refresh() {
      holder.innerHTML = '';
      holder.appendChild(dataTable({columns: [], rows: null}));
      try {
        const params = new URLSearchParams();
        if (shopStatus) params.set('status', shopStatus);
        if (shopQuery) params.set('q', shopQuery);
        const qs = params.toString();
        const d = await api('/platform/orders' + (qs ? `?${qs}` : ''));
        holder.innerHTML = '';
        holder.appendChild(dataTable({
          empty: '暂无订单',
          columns: [
            {key: 'order_no', label: '订单号', render: o => el('code', {title: o.order_no}, o.order_no)},
            {key: 'buyer_email', label: '买家', render: o => o.buyer_email || '—'},
            {key: 'items', label: '商品', sortable: false, render: o =>
              (o.items || []).map(i => `${i.product_name} ×${i.qty}`).join('、') || '—'},
            {key: 'total_cents', label: '金额', render: o => money(o.total_cents, o.currency)},
            {key: 'address', label: '收货地', sortable: false, render: o => {
              const a = o.address || {};
              return el('span', {class: 'dim', title: JSON.stringify(a)},
                `${a.city || ''} ${a.country || ''}`);
            }},
            {key: 'status', label: '状态', render: o => statusBadge(o.status)},
            {key: 'created_at', label: '下单时间', render: o => fmtTime(o.created_at)},
            {key: '_act', label: '操作', sortable: false, render: o => el('span', {class: 'toolbar'},
              el('button', {class: 'mini ghost',
                  onclick: () => orderDetailDlg(o)}, '详情'),
              o.status === 'paid'
                  && !(o.shipments || (o.shipment ? [o.shipment] : [])).length
                ? el('button', {class: 'mini', onclick: () => shipDlg(o)}, '发货') : null,
              // 每个包裹一个轨迹入口。只给一个的话，其余包裹的轨迹无从查看。
              ...(o.shipments || (o.shipment ? [o.shipment] : [])).map(
                (s, i, arr) => el('button', {class: 'mini ghost',
                    onclick: () => trackingDlg(s)},
                  arr.length > 1 ? `轨迹${i + 1}` : '轨迹')),
              // 与后端 REFUNDABLE_STATUSES 对齐；partially_refunded 必须在内，
              // 否则第一次部分退款之后管理端就再也点不出退款按钮。
              ['paid', 'partially_shipped', 'shipped', 'delivered',
               'partially_refunded'].includes(o.status)
                ? el('button', {class: 'mini ghost',
                    onclick: () => refundOrder(o)}, '退款') : null)},
          ],
          rows: d.orders,
        }));
      } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
    }
    refresh();
  }

  function orderDetailDlg(o) {
    const a = o.address || {};
    const row = (k, v) => el('div', {style: 'display:flex;gap:8px;padding:3px 0'},
      el('span', {class: 'dim', style: 'min-width:90px'}, k),
      el('span', {}, v ?? '—'));
    const body = el('div', {},
      row('订单号', el('code', {}, o.order_no)),
      row('状态', statusBadge(o.status)),
      row('买家', o.buyer_email || '—'),
      row('下单时间', fmtTime(o.created_at)),
      row('支付时间', o.paid_at ? fmtTime(o.paid_at) : '未支付'),
      el('hr', {style: 'margin:8px 0;opacity:.3'}),
      ...(o.items || []).map(i => row('商品', `${i.product_name} ×${i.qty}（单价 ${money(i.unit_price_cents, o.currency)}）`)),
      row('小计', money(o.subtotal_cents ?? 0, o.currency)),
      row('运费', money(o.shipping_fee_cents ?? 0, o.currency)),
      o.discount_cents ? row('优惠券折扣', `-${money(o.discount_cents, o.currency)}${o.coupon_code ? `（${o.coupon_code}）` : ''}`) : null,
      row('实付总额', el('b', {}, money(o.total_cents, o.currency))),
      el('hr', {style: 'margin:8px 0;opacity:.3'}),
      row('收件人', `${a.name || ''} ${a.phone || ''}`.trim()),
      row('收货地址', [a.line1, a.line2, a.city, a.state, a.zip, a.country]
        .filter(Boolean).join(', ') || '—'),
      // 多运单时逐条列出。只显示一条会让管理员以为其余包裹还没发出去，
      // 进而重复发货。
      ...(() => {
        const ps = o.shipments || (o.shipment ? [o.shipment] : []);
        if (!ps.length) return [];
        return [el('div', {},
          el('hr', {style: 'margin:8px 0;opacity:.3'}),
          ...ps.map(s => row('物流',
            `${s.carrier} / ${s.tracking_no}（${s.status}）`)))];
      })());
    openModal(`订单详情 — ${o.order_no}`, body,
      el('button', {class: 'ghost', onclick: closeModal}, '关闭'));
  }

  async function refundOrder(o) {
    const tip = o.status === 'paid'
      ? '该订单尚未发货，退款后库存将自动回补。'
      : '该订单已发货，退款不会回补库存。';
    if (!await confirmDlg(`对订单 ${o.order_no}（${money(o.total_cents, o.currency)}）发起全额退款？\n${tip}`)) return;
    try {
      const r = await api(`/platform/orders/${o.id}/refund`, {method: 'POST'});
      toast(`已退款${r.restocked ? '并回补库存' : ''}`, 'success');
      renderShopOrders();
    } catch (e) { toast(e.message, 'error'); }
  }

  function shipDlg(o) {
    const carrier = el('input', {type: 'text', placeholder: '如 DHL / YunExpress'});
    const trackingNo = el('input', {type: 'text', placeholder: '运单号'});
    openModal(`发货 — ${o.order_no}`, el('div', {class: 'form'},
      field('承运商 *', carrier),
      field('运单号 *', trackingNo, '提交后自动注册 17TRACK，失败不阻塞发货')), [
      el('button', {class: 'ghost', onclick: closeModal}, '取消'),
      el('button', {onclick: async () => {
        if (!carrier.value.trim() || !trackingNo.value.trim()) {
          toast('请填写承运商与运单号', 'error');
          return;
        }
        try {
          const r = await api(`/platform/orders/${o.id}/ship`, {method: 'POST',
            body: JSON.stringify({carrier: carrier.value.trim(),
                                  tracking_no: trackingNo.value.trim()})});
          closeModal();
          toast(r.track17_registered ? '已发货并注册轨迹跟踪'
            : '已发货（17TRACK 注册将由轮询任务重试）', 'success');
          renderShopOrders();
        } catch (e) { toast(e.message, 'error'); }
      }}, '确认发货'),
    ]);
  }

  async function trackingDlg(shipment) {
    let t;
    try { t = await api(`/platform/shipments/${shipment.id}/tracking`); }
    catch (e) { toast(e.message, 'error'); return; }
    openModal(`轨迹 — ${t.carrier} ${t.tracking_no}`,
      el('div', {},
        el('p', {}, el('b', {}, '状态：'), statusBadge(t.status),
          t.track17_registered ? el('span', {class: 'dim'}, ' · 已注册 17TRACK')
            : el('span', {class: 'badge failed'}, ' 未注册 17TRACK')),
        ...(t.events || []).map(ev => el('div', {class: 'dim',
          style: 'padding:4px 0;border-bottom:1px solid rgba(255,255,255,.06)'},
          `${fmtTime(ev.occurred_at)} · ${ev.location || ''} · ${ev.description}`)),
        !(t.events || []).length ? el('p', {class: 'dim'}, '暂无轨迹事件') : null),
      [el('button', {class: 'ghost', onclick: closeModal}, '关闭')]);
  }

  /* ---------- 售后审批 ---------- */
  let rrStatus = '';

  async function renderAftersale() {
    const c = $('aftersaleContent');
    c.innerHTML = '';
    const sSel = el('select', {onchange: () => { rrStatus = sSel.value; refresh(); }},
      ...['', 'pending', 'approved', 'rejected']
        .map(s => el('option', {value: s, selected: s === rrStatus}, s || '全部状态')));
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '🛟 售后退款审批'), sSel,
      el('button', {class: 'mini ghost', onclick: refresh}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);

    async function refresh() {
      holder.innerHTML = '';
      holder.appendChild(dataTable({columns: [], rows: null}));
      try {
        const q = rrStatus ? `?status=${rrStatus}` : '';
        const d = await api('/platform/refund-requests' + q);
        holder.innerHTML = '';
        holder.appendChild(dataTable({
          empty: '暂无售后申请',
          columns: [
            {key: 'order_no', label: '订单号', render: r => el('code', {title: r.order_no}, r.order_no)},
            {key: 'buyer_email', label: '买家', render: r => r.buyer_email || '—'},
            {key: 'total_cents', label: '金额', render: r => money(r.total_cents, r.currency)},
            {key: 'order_status', label: '订单状态', render: r => statusBadge(r.order_status)},
            {key: 'reason', label: '理由', sortable: false, render: r =>
              el('span', {class: 'dim', title: r.reason || ''},
                (r.reason || '未填写').slice(0, 30) + ((r.reason || '').length > 30 ? '…' : ''))},
            {key: 'status', label: '审批状态', render: r => statusBadge(
              {pending: 'awaiting_approval', approved: 'completed',
               rejected: 'failed'}[r.status] || r.status)},
            {key: 'created_at', label: '申请时间', render: r => fmtTime(r.created_at)},
            {key: '_act', label: '操作', sortable: false, render: r =>
              r.status === 'pending' ? el('span', {class: 'toolbar'},
                el('button', {class: 'mini', onclick: () => reviewRR(r, true)}, '通过退款'),
                el('button', {class: 'mini danger', onclick: () => reviewRR(r, false)}, '拒绝'))
              : (r.refund_id ? el('code', {class: 'dim', title: r.refund_id}, r.refund_id) : '—')},
          ],
          rows: d.refund_requests,
        }));
      } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
    }
    refresh();

    async function reviewRR(r, approve) {
      const msg = approve
        ? `通过订单 ${r.order_no} 的退款申请？将全额退款 ${money(r.total_cents, r.currency)}，未发货订单自动回补库存。`
        : `拒绝订单 ${r.order_no} 的退款申请？买家将收到通知。`;
      if (!await confirmDlg(msg)) return;
      try {
        await api(`/platform/refund-requests/${r.id}/${approve ? 'approve' : 'reject'}`,
          {method: 'POST'});
        toast(approve ? '已退款并通知买家' : '已拒绝并通知买家', 'success');
        refresh();
      } catch (e) { toast(e.message, 'error'); }
    }
  }

  /* ---------- 优惠券 ---------- */
  async function renderPurchaseOrders() {
    const c = $('poContent');
    c.innerHTML = '';
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '📦 采购单'),
      el('span', {class: 'spacer'}),
      el('button', {class: 'mini', onclick: poCreateDlg}, '+ 新建采购单'),
      el('button', {class: 'mini ghost', onclick: renderPurchaseOrders}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);
    holder.appendChild(dataTable({columns: [], rows: null}));
    try {
      const d = await api('/platform/purchase-orders');
      holder.innerHTML = '';
      holder.appendChild(dataTable({
        empty: '暂无采购单',
        columns: [
          {key: 'po_no', label: '单号', render: po => el('code', {}, po.po_no)},
          {key: 'supplier', label: '供应商', render: po => po.supplier || '—'},
          {key: 'status', label: '状态', render: po =>
            el('span', {class: 'badge'}, PO_ZH[po.status] || po.status)},
          {key: 'lines', label: '行数', render: po => `${(po.lines || []).length} 行`},
          {key: 'expected_at', label: '预计到仓',
           render: po => po.expected_at ? fmtTime(po.expected_at) : '—'},
          {key: 'created_at', label: '创建', render: po => fmtTime(po.created_at)},
          {key: '_act', label: '操作', sortable: false, render: po => {
            const acts = [el('button', {class: 'mini ghost',
              onclick: () => poDetailDlg(po)}, '明细')];
            if (po.status === 'draft') {
              acts.push(el('button', {class: 'mini', onclick: async () => {
                try {
                  await api(`/platform/purchase-orders/${po.id}/submit`,
                    {method: 'POST'});
                  toast('已提交供应商', 'success');
                  renderPurchaseOrders();
                } catch (e) { toast(e.message, 'error'); }
              }}, '下单'));
              acts.push(el('button', {class: 'mini danger', onclick: async () => {
                if (!await confirmDlg(`取消采购单 ${po.po_no}？`)) return;
                try {
                  await api(`/platform/purchase-orders/${po.id}/cancel`,
                    {method: 'POST'});
                  toast('已取消', 'success');
                  renderPurchaseOrders();
                } catch (e) { toast(e.message, 'error'); }
              }}, '取消'));
            }
            if (po.status === 'ordered' || po.status === 'partial') {
              acts.push(el('button', {class: 'mini',
                onclick: () => poReceiveDlg(po)}, '到仓'));
            }
            return el('span', {class: 'toolbar'}, ...acts);
          }},
        ],
        rows: d.purchase_orders,
      }));
    } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
  }

  function poDetailDlg(po) {
    const holder = el('div', {});
    holder.appendChild(el('p', {class: 'dim'},
      `${po.supplier || '未填供应商'} · ${PO_ZH[po.status] || po.status}`));
    holder.appendChild(dataTable({
      empty: '无明细',
      columns: [
        {key: 'product_id', label: '商品', render: ln => el('code', {},
          ln.product_id.slice(0, 8))},
        {key: 'variant_id', label: 'SKU', render: ln =>
          ln.variant_id ? el('code', {}, ln.variant_id.slice(0, 8)) : '主档'},
        {key: 'qty', label: '订购'},
        {key: 'received_qty', label: '已收'},
      ],
      rows: po.lines || [],
    }));
    openModal(`采购单 ${po.po_no}`, holder,
      el('button', {class: 'ghost', onclick: closeModal}, '关闭'));
  }

  function poReceiveDlg(po) {
    const inputs = {};
    const form = el('div', {class: 'form'});
    (po.lines || []).forEach(ln => {
      const remain = Math.max(0, ln.qty - ln.received_qty);
      const inp = el('input', {type: 'number', min: '0', max: String(remain),
        value: String(remain), disabled: remain <= 0});
      inputs[ln.id] = inp;
      form.appendChild(el('div', {},
        el('label', {},
          `${ln.variant_id ? 'SKU ' + ln.variant_id.slice(0, 8)
            : '商品 ' + ln.product_id.slice(0, 8)} · 剩余 ${remain}`),
        inp));
    });
    openModal(`到仓收货 — ${po.po_no}`, form, [
      el('button', {class: 'ghost', onclick: closeModal}, '取消'),
      el('button', {onclick: async () => {
        const lines = Object.entries(inputs)
          .map(([line_id, inp]) => ({line_id, qty: parseInt(inp.value || '0', 10)}))
          .filter(x => x.qty > 0);
        if (!lines.length) { toast('请填写到仓数量', 'error'); return; }
        try {
          await api(`/platform/purchase-orders/${po.id}/receive`, {
            method: 'POST', body: JSON.stringify({lines})});
          closeModal();
          toast('库存已校准', 'success');
          renderPurchaseOrders();
        } catch (e) { toast(e.message, 'error'); }
      }}, '确认收货'),
    ]);
  }

  async function poCreateDlg() {
    let products = [];
    try {
      products = (await api('/platform/products')).products || [];
    } catch (e) { toast(e.message, 'error'); return; }
    if (!products.length) { toast('请先创建商品', 'error'); return; }
    const supplier = el('input', {type: 'text', placeholder: '供应商名称'});
    const expected = el('input', {type: 'date'});
    const note = el('input', {type: 'text', placeholder: '备注'});
    const productSel = el('select', {},
      ...products.map(p => el('option', {value: p.id},
        `${p.name}（库存 ${p.stock}）`)));
    const qty = el('input', {type: 'number', min: '1', value: '10'});
    openModal('新建采购单', el('div', {class: 'form'},
      field('供应商', supplier),
      field('预计到仓', expected),
      field('备注', note),
      field('商品 *', productSel),
      field('数量 *', qty)), [
      el('button', {class: 'ghost', onclick: closeModal}, '取消'),
      el('button', {onclick: async () => {
        const body = {
          supplier: supplier.value.trim(),
          expected_at: expected.value
            ? new Date(expected.value).toISOString() : null,
          note: note.value.trim(),
          lines: [{product_id: productSel.value,
                   qty: parseInt(qty.value || '0', 10)}],
        };
        if (!body.lines[0].product_id || body.lines[0].qty < 1) {
          toast('请选择商品并填写数量', 'error'); return;
        }
        try {
          await api('/platform/purchase-orders', {
            method: 'POST', body: JSON.stringify(body)});
          closeModal();
          toast('采购单已创建', 'success');
          renderPurchaseOrders();
        } catch (e) { toast(e.message, 'error'); }
      }}, '创建草稿'),
    ]);
  }

  async function renderCoupons() {
    const c = $('couponsContent');
    c.innerHTML = '';
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '🎫 优惠券'),
      el('span', {class: 'spacer'}),
      el('button', {class: 'mini', onclick: () => couponDlg(null)}, '+ 新增优惠券'),
      el('button', {class: 'mini ghost', onclick: renderCoupons}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);
    holder.appendChild(dataTable({columns: [], rows: null}));
    try {
      const d = await api('/platform/coupons');
      holder.innerHTML = '';
      holder.appendChild(dataTable({
        empty: '暂无优惠券',
        columns: [
          {key: 'code', label: '优惠码', render: cp => el('code', {}, cp.code)},
          {key: 'value', label: '优惠', render: cp => cp.kind === 'percent'
            ? `${cp.value}% OFF` : money(cp.value)},
          {key: 'min_subtotal_cents', label: '门槛', render: cp =>
            cp.min_subtotal_cents ? `满 ${money(cp.min_subtotal_cents)}` : '无门槛'},
          {key: 'used', label: '用量', sortable: false, render: cp =>
            `${cp.used_count}${cp.max_uses ? ' / ' + cp.max_uses : ''}`},
          {key: 'expires_at', label: '有效期', render: cp =>
            cp.expires_at ? fmtTime(cp.expires_at) : '长期有效'},
          {key: 'active', label: '状态', render: cp => cp.active
            ? el('span', {class: 'badge completed'}, '生效中')
            : el('span', {class: 'badge failed'}, '已停用')},
          {key: '_act', label: '操作', sortable: false, render: cp => el('span', {class: 'toolbar'},
            el('button', {class: 'mini ghost', onclick: () => couponUsagesDlg(cp)}, '明细'),
            el('button', {class: 'mini ghost', onclick: () => couponDlg(cp)}, '编辑'),
            el('button', {class: 'mini danger', onclick: async () => {
              if (!await confirmDlg(`删除优惠券 ${cp.code}？已下单的订单不受影响。`)) return;
              try {
                await api(`/platform/coupons/${cp.id}`, {method: 'DELETE'});
                toast('优惠券已删除', 'success');
                renderCoupons();
              } catch (e) { toast(e.message, 'error'); }
            }}, '删除'))},
        ],
        rows: d.coupons,
      }));
    } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
  }

  async function couponUsagesDlg(cp) {
    const holder = el('div', {}, el('p', {class: 'dim'}, '加载中…'));
    openModal(`优惠券明细 — ${cp.code}`, holder,
      el('button', {class: 'ghost', onclick: closeModal}, '关闭'));
    try {
      const d = await api(`/platform/coupons/${cp.id}/usages`);
      holder.innerHTML = '';
      if (!d.usages.length) {
        holder.appendChild(el('p', {class: 'dim'}, '暂无使用记录'));
        return;
      }
      holder.appendChild(dataTable({
        empty: '暂无使用记录',
        columns: [
          {key: 'order_no', label: '订单号', render: u => el('code', {}, u.order_no)},
          {key: 'status', label: '状态', render: u => statusBadge(u.status)},
          {key: 'discount_cents', label: '折扣',
           render: u => '-' + money(u.discount_cents, u.currency)},
          {key: 'total_cents', label: '实付',
           render: u => money(u.total_cents, u.currency)},
          {key: 'buyer_email', label: '买家', render: u => u.buyer_email || '—'},
          {key: 'created_at', label: '下单时间', render: u => fmtTime(u.created_at)},
        ],
        rows: d.usages,
      }));
    } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
  }

  function uploadProductImage(urlInp) {
    const fileInp = el('input', {type: 'file', accept: 'image/png,image/jpeg,image/webp,image/gif'});
    fileInp.onchange = async () => {
      const f = fileInp.files && fileInp.files[0];
      if (!f) return;
      if (f.size > 2 * 1024 * 1024) { toast('图片超过 2MB', 'error'); return; }
      try {
        const fd = new FormData();
        fd.append('file', f);
        const resp = await fetch('/v1/platform/products/upload-image', {
          method: 'POST',
          headers: {'Authorization': 'Bearer ' + localStorage.getItem('token')},
          body: fd});
        const d = await resp.json();
        if (!resp.ok) throw new Error(d.detail || resp.statusText);
        urlInp.value = d.url;
        toast('图片已上传，保存商品后生效', 'success');
      } catch (e) { toast(e.message, 'error'); }
    };
    fileInp.click();
  }

  function couponDlg(cp) {
    const v = cp || {};
    const code = el('input', {type: 'text', value: v.code || '',
      placeholder: '如 SUMMER20'});
    const kind = el('select', {},
      el('option', {value: 'percent', selected: (v.kind || 'percent') === 'percent'}, '百分比折扣'),
      el('option', {value: 'fixed', selected: v.kind === 'fixed'}, '固定减额'));
    const value = el('input', {type: 'number',
      value: v.kind === 'fixed' ? String((v.value ?? 0) / 100) : String(v.value ?? 10)});
    const minSub = el('input', {type: 'number',
      value: String(((v.min_subtotal_cents ?? 0) / 100))});
    const maxUses = el('input', {type: 'number', value: String(v.max_uses ?? 0)});
    const expires = el('input', {type: 'text',
      value: v.expires_at ? v.expires_at.slice(0, 19) : '',
      placeholder: '如 2026-12-31T23:59:59，留空=长期'});
    const active = el('input', {type: 'checkbox', checked: v.active !== false});
    openModal(cp ? `编辑优惠券 — ${cp.code}` : '新增优惠券', el('div', {class: 'form'},
      field('优惠码 *', code, '不区分大小写，自动转大写'),
      field('类型', kind),
      field('优惠值 *', value, '百分比为 1-100；固定减额单位为元'),
      field('最低消费（元）', minSub, '0 = 无门槛'),
      field('限用次数', maxUses, '0 = 不限次'),
      field('过期时间', expires, 'ISO 格式，留空为长期有效'),
      field('启用', active)), [
      el('button', {class: 'ghost', onclick: closeModal}, '取消'),
      el('button', {onclick: async () => {
        const body = {
          code: code.value.trim(),
          kind: kind.value,
          value: kind.value === 'fixed'
            ? Math.round(parseFloat(value.value || '0') * 100)
            : parseInt(value.value || '0', 10),
          min_subtotal_cents: Math.round(parseFloat(minSub.value || '0') * 100),
          max_uses: parseInt(maxUses.value || '0', 10),
          expires_at: expires.value.trim() || null,
          active: active.checked,
        };
        if (!body.code) { toast('请填写优惠码', 'error'); return; }
        try {
          await api(cp ? `/platform/coupons/${cp.id}` : '/platform/coupons',
            {method: cp ? 'PUT' : 'POST', body: JSON.stringify(body)});
          closeModal();
          toast(cp ? '优惠券已更新' : '优惠券已创建', 'success');
          renderCoupons();
        } catch (e) { toast(e.message, 'error'); }
      }}, '保存'),
    ]);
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
