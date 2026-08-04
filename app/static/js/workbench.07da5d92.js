/* === 桌面端工作台：工件 / 记忆 / 沙箱状态 / 用量预算 ===
   全部复用既有 /v1 API，权限由后端租户隔离保证 */
const Workbench = (() => {
  const SUBS = [['artifacts', '工件'], ['memories', '记忆'],
                ['sandbox', '沙箱'], ['usage', '用量与预算']];

  function show(sub) {
    $('wbNav').innerHTML = '';
    SUBS.forEach(([k, label]) => $('wbNav').appendChild(
      el('a', {href: `#/workbench/${k}`, class: k === sub ? 'active' : ''}, label)));
    ({artifacts: renderArtifacts, memories: renderMemories,
      sandbox: renderSandbox, usage: renderUsage}[sub] || renderArtifacts)();
  }

  const tableHolder = () => {
    const holder = el('div', {});
    holder.appendChild(dataTable({columns: [], rows: null}));
    return holder;
  };

  /* ── 工件：列表 + 预签名下载 ── */
  async function renderArtifacts() {
    const c = $('wbContent');
    c.innerHTML = '';
    c.appendChild(el('div', {class: 'toolbar'},
      el('button', {class: 'mini ghost', onclick: renderArtifacts}, '↻ 刷新')));
    const holder = tableHolder();
    c.appendChild(holder);
    try {
      const arts = await api('/artifacts');
      const rows = Array.isArray(arts) ? arts : (arts.items || []);
      holder.innerHTML = '';
      holder.appendChild(dataTable({
        empty: '暂无工件',
        columns: [
          {key: 'name', label: '名称'},
          {key: 'mime', label: '类型'},
          {key: 'size', label: '大小', render: a => fmtSize(a.size || 0)},
          {key: '_', label: '操作', sortable: false, render: a =>
            el('button', {class: 'mini ghost', onclick: async () => {
              try {
                const d = await api(`/artifacts/${a.id}/download`);
                window.open(d.url, '_blank', 'noopener');
              } catch (e) { toast(e.message, 'error'); }
            }}, '下载')},
        ],
        rows,
      }));
    } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
  }

  /* ── 记忆：列表 / 置顶 / 删除 / 新建笔记 ── */
  async function renderMemories() {
    const c = $('wbContent');
    c.innerHTML = '';
    c.appendChild(el('div', {class: 'toolbar'},
      el('button', {onclick: memoryForm}, '+ 新建记忆'),
      el('button', {class: 'mini ghost', onclick: renderMemories}, '↻ 刷新')));
    const holder = tableHolder();
    c.appendChild(holder);
    try {
      const qs = S.workspaceId ? `?workspace_id=${encodeURIComponent(S.workspaceId)}&limit=20` : '?limit=20';
      const mems = await api('/memories' + qs);
      const rows = Array.isArray(mems) ? mems : (mems.items || []);
      holder.innerHTML = '';
      holder.appendChild(dataTable({
        empty: '暂无记忆',
        columns: [
          {key: 'title', label: '标题', render: m =>
            el('span', {}, m.title || '(无标题)', m.pinned ? ' 📌' : '')},
          {key: 'scope', label: '作用域'},
          {key: 'kind', label: '类型'},
          {key: 'content', label: '内容', sortable: false, render: m =>
            el('span', {class: 'dim', title: m.content || ''}, (m.content || '').slice(0, 48))},
          {key: 'updated_at', label: '更新时间', render: m => fmtTime(m.updated_at)},
          {key: '_', label: '操作', sortable: false, render: m =>
            el('div', {class: 'row'},
              el('button', {class: 'mini ghost', onclick: async () => {
                try {
                  await api(`/memories/${m.id}`, {method: 'PATCH',
                    body: JSON.stringify({pinned: !m.pinned, workspace_id: S.workspaceId || undefined})});
                  renderMemories();
                } catch (e) { toast(e.message, 'error'); }
              }}, m.pinned ? '取消置顶' : '置顶'),
              el('button', {class: 'mini danger', onclick: async () => {
                if (!await confirmDlg(`删除记忆「${m.title || shortId(m.id)}」？`)) return;
                try {
                  const qs = S.workspaceId ? `?workspace_id=${encodeURIComponent(S.workspaceId)}` : '';
                  await api(`/memories/${m.id}${qs}`, {method: 'DELETE'});
                  toast('已删除', 'success');
                  renderMemories();
                } catch (e) { toast(e.message, 'error'); }
              }}, '删除'))},
        ],
        rows,
      }));
    } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
  }

  function memoryForm() {
    const f = {
      title: el('input', {placeholder: '标题（可选）'}),
      content: el('textarea', {rows: 4, placeholder: '要记住的内容…'}),
      scope: el('select', {},
        el('option', {value: 'workspace'}, 'workspace'),
        el('option', {value: 'user'}, 'user')),
    };
    const errBox = el('div', {class: 'err-text'});
    openModal('新建记忆', el('div', {class: 'form'},
      field('标题', f.title),
      field('内容', f.content),
      field('作用域', f.scope),
      errBox), [
      el('button', {class: 'ghost', onclick: closeModal}, '取消'),
      el('button', {onclick: async () => {
        const content = f.content.value.trim();
        if (!content) { errBox.textContent = '内容不能为空'; return; }
        try {
          await api('/memories', {method: 'POST', body: JSON.stringify({
            title: f.title.value.trim(),
            content,
            scope: f.scope.value,
            kind: 'note',
            workspace_id: S.workspaceId || undefined,
          })});
          closeModal();
          toast('已保存', 'success');
          renderMemories();
        } catch (e) { errBox.textContent = e.message; }
      }}, '保存'),
    ]);
  }

  /* ── 沙箱状态（只读；终止操作属于治理动作，在管理端执行）── */
  async function renderSandbox() {
    const c = $('wbContent');
    c.innerHTML = '';
    c.appendChild(el('div', {class: 'toolbar'},
      el('button', {class: 'mini ghost', onclick: renderSandbox}, '↻ 刷新'),
      isAdmin()
        ? el('a', {href: '/admin/#/ops/sandboxes', class: 'banner-link'}, '前往管理端终止沙箱')
        : el('span', {class: 'dim'}, '终止沙箱需管理员在管理端操作')));
    const holder = tableHolder();
    c.appendChild(holder);
    try {
      const sbs = await api('/sandboxes');
      const rows = Array.isArray(sbs) ? sbs : (sbs.items || []);
      holder.innerHTML = '';
      holder.appendChild(dataTable({
        empty: '无活跃沙箱',
        columns: [
          {key: 'session_id', label: 'Session', render: s => el('code', {}, shortId(s.session_id))},
          {key: 'status', label: '状态', render: s => statusBadge(s.status)},
          {key: 'pod', label: 'Pod', render: s => s.pod || '—'},
          {key: 'created_at', label: '创建时间', render: s => fmtTime(s.created_at)},
        ],
        rows,
      }));
    } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
  }

  /* ── 用量与预算 ── */
  async function renderUsage() {
    const c = $('wbContent');
    c.innerHTML = '';
    c.appendChild(el('div', {class: 'toolbar'},
      el('button', {class: 'mini ghost', onclick: renderUsage}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);
    try {
      const [summary, budget] = await Promise.all([
        api('/usage/summary?days=7'),
        api('/usage/budget'),
      ]);
      const cards = el('div', {class: 'form card'});
      Object.entries(summary || {}).forEach(([kind, total]) =>
        cards.appendChild(field(kind, el('input', {value: String(total), readonly: true}))));
      if (!Object.keys(summary || {}).length) cards.appendChild(el('p', {class: 'dim'}, '近 7 天暂无用量'));
      const b = budget || {};
      cards.appendChild(el('h4', {style: 'margin-top:12px'}, '今日预算'));
      [['已用 USD', b.used_usd != null ? `$${(+b.used_usd).toFixed(4)}` : '—'],
       ['每日上限 USD', b.limit_usd ? `$${(+b.limit_usd).toFixed(2)}` : '不限'],
       ['剩余 USD', b.remaining_usd != null ? `$${(+b.remaining_usd).toFixed(4)}` : '—']].forEach(([k, v]) =>
        cards.appendChild(field(k, el('input', {value: String(v), readonly: true}))));
      holder.appendChild(cards);
    } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
  }

  return {show};
})();
