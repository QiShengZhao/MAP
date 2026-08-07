/* AI 采购助手对话：浮动按钮 + 对话框交互。
   依赖：I18n（已在 index.html 加载）、api() 全局 fetch 封装。
   后端：POST /v1/shop/ai-chat（当前为规则引擎占位）。*/
(() => {
  const $ = id => document.getElementById(id);
  const I18nRef = typeof I18n !== 'undefined' ? I18n : null;
  const t = (k) => (I18nRef ? I18nRef.t(k) : k);
  const api = async (path, opt = {}) => {
    const r = await fetch('/v1' + path, {
      method: 'POST',
      ...opt,
      headers: {
        'Content-Type': 'application/json',
        ...(opt.headers || {}),
      },
    });
    if (!r.ok) {
      let detail = r.statusText;
      try {
        const j = await r.json();
        detail = (j && typeof j.detail === 'string') ? j.detail : JSON.stringify(j.detail || j);
      } catch (_) {}
      throw Object.assign(new Error(detail || ('HTTP ' + r.status)), {status: r.status});
    }
    return r.status === 204 ? null : r.json();
  };
  const locale = () => (I18nRef ? I18nRef.locale() : 'en');

  const fab     = $('sfAiFab');          // 可选：FAB 浮动按钮（如已移除则为 null）
  const panel   = $('sfAiPanel');
  if (!panel) return;                    // 仅 shopfront 加载 + 面板存在时运行

  const closeBtn = $('sfAiClose');
  const minBtn   = $('sfAiMin');
  const msgsEl   = $('sfAiMsgs');
  const inputEl  = $('sfAiInput');
  const sendBtn  = $('sfAiSend');

  // 属性级 i18n：把 panel 内所有 [data-i18n]/[data-i18n-ph] 翻译成当前语种文案
  function applyPanelI18n() {
    panel.querySelectorAll('[data-i18n]').forEach(el => {
      const k = el.getAttribute('data-i18n');
      const v = t(k);
      if (v && v !== k) el.textContent = v;
    });
    panel.querySelectorAll('[data-i18n-ph]').forEach(el => {
      const k = el.getAttribute('data-i18n-ph');
      const v = t(k);
      if (v && v !== k) el.placeholder = v;
    });
  }
  applyPanelI18n();

  let busy = false;
  let messages = [];                 // 会话历史（仅保留最近 N 条）

  // ---------- 行为 ----------
  function open() {
    panel.hidden = false;
    if (fab) fab.hidden = true;
    inputEl?.focus();
    scrollMsgs();
  }
  function close() {
    // 关闭时回收资源：清空消息与会话历史，下次开是干净的新会话
    msgsEl.innerHTML = '';
    messages = [];
    inputEl.value = '';
    inputEl.style.height = 'auto';
    panel.classList.remove('minimized');
    panel.hidden = true;
    if (fab) fab.hidden = false;
  }
  function minimize() {
    // 折叠面板到顶部窄条（保留对话历史），不释放资源、不清空消息
    panel.classList.toggle('minimized');
  }

  // FAB 按钮点击兜底（可选——FAB 可能不存在，由其他入口触发）
  if (fab) fab.addEventListener('click', e => {
    e.preventDefault();
    e.stopPropagation();
    if (panel.hidden) open();
    else panel.classList.remove('minimized');  // 再次点击 FAB 取消最小化
  });
  closeBtn.addEventListener('click', e => {
    e.preventDefault();
    e.stopPropagation();
    close();
  });
  if (minBtn) minBtn.addEventListener('click', e => {
    e.preventDefault();
    e.stopPropagation();
    minimize();
  });
  // 给 closeBtn 加 z-index 防御，确保任何状态下都可点
  closeBtn.style.position = 'relative';
  closeBtn.style.zIndex = '10';
  closeBtn.style.pointerEvents = 'auto';
  if (fab) {
    fab.style.position = 'fixed';
    fab.style.zIndex = '1000';
    fab.style.pointerEvents = 'auto';
  }

  // ESC 关闭（最小化状态按下 ESC 也直接关闭）
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !panel.hidden) close();
  });

  // 建议问题 chip
  panel.querySelectorAll('.sf-ai-sg').forEach(btn => {
    btn.addEventListener('click', () => {
      inputEl.value = btn.innerText.trim();
      send();
      inputEl.focus();
    });
  });

  // 顶部 / 底部快速入口 chip（image / list / compare / trend）
  panel.querySelectorAll('[data-action]').forEach(btn => {
    btn.addEventListener('click', () => {
      const a = btn.dataset.action;
      const prompts = {
        image:   t('ai.prompt.image'),
        list:    t('ai.prompt.list'),
        compare: t('ai.prompt.compare'),
        trend:   t('ai.prompt.trend'),
      };
      inputEl.value = prompts[a] || btn.innerText.trim();
      send();
    });
  });

  // 发送
  sendBtn.addEventListener('click', send);
  inputEl.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  });
  // 自动撑高
  inputEl.addEventListener('input', () => {
    inputEl.style.height = 'auto';
    inputEl.style.height = Math.min(inputEl.scrollHeight, 100) + 'px';
  });

  function addMsg(role, text) {
    const div = document.createElement('div');
    div.className = 'sf-ai-msg ' + (role === 'user' ? 'user'
                          : role === 'error' ? 'error' : 'bot');
    div.textContent = text;
    msgsEl.appendChild(div);
    scrollMsgs();
    return div;
  }
  function scrollMsgs() {
    msgsEl.scrollTop = msgsEl.scrollHeight;
  }

  // 打字机：把文本逐段写入 bot 气泡
  function typewrite(el, text, speed = 14) {
    el.textContent = '';
    let i = 0;
    const timer = setInterval(() => {
      i += 2;
      el.textContent = text.slice(0, i);
      scrollMsgs();
      if (i >= text.length) {
        clearInterval(timer);
        el.textContent = text;
        scrollMsgs();
      }
    }, speed);
  }

  const esc = s => String(s ?? '').replace(/[&<>"']/g,
    c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

  // 推荐商品卡片：横向滚动，点击进详情
  function renderProducts(products) {
    if (!products || !products.length) return;
    const wrap = document.createElement('div');
    wrap.className = 'sf-ai-products';
    for (const p of products.slice(0, 6)) {
      const card = document.createElement('button');
      card.type = 'button';
      card.className = 'sf-ai-pcard';
      card.title = p.description || p.name;
      card.innerHTML =
        `<span class="sf-ai-pimg">${
          p.image_url ? `<img src="${esc(p.image_url)}" alt="" loading="lazy">`
                      : ''}</span>` +
        `<span class="sf-ai-pname">${esc(p.name)}</span>` +
        `<span class="sf-ai-pprice">${
          I18nRef ? I18nRef.money(p.price_cents, p.currency)
                   : '$' + (p.price_cents / 100)}</span>`;
      card.addEventListener('click', () => {
        try { Shop.openProduct(p.id); } catch (_) { /* 无 Shop 上下文时忽略 */ }
      });
      wrap.appendChild(card);
    }
    msgsEl.appendChild(wrap);
    scrollMsgs();
  }

  async function send() {
    if (busy) return;
    const text = (inputEl.value || '').trim();
    if (!text) return;
    busy = true;
    sendBtn.disabled = true;
    addMsg('user', text);
    inputEl.value = '';
    inputEl.style.height = 'auto';

    messages.push({role: 'user', content: text});
    if (messages.length > 20) messages = messages.slice(-20);

    try {
      const data = await api('/shop/ai-chat', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({messages, lang: locale()}),
      });
      if (data && data.reply) {
        const el = addMsg('bot', '');
        typewrite(el, data.reply);
        messages.push({role: 'assistant', content: data.reply});
        renderProducts(data.products);
      } else if (data && data.detail) {
        addMsg('error', data.detail);
      } else {
        addMsg('error', t('ai.errorGeneric'));
      }
    } catch (e) {
      const msg = (e && e.detail) || (e && e.message) || t('ai.errorNetwork');
      addMsg('error', msg);
    } finally {
      busy = false;
      sendBtn.disabled = false;
      inputEl.focus();
    }
  }

  // FAB 已移除：面板改由其他入口触发（如 footer 链接/订单页/产品详情）打开。
  // 这里不再自动展示任何按钮，panel 保持 hidden 直到外部触发。

  // 语言切换时不需要重建 DOM，文案由 [data-i18n] 自动随 I18n.t 重绘
  if (I18nRef && I18nRef.onChange) {
    I18nRef.onChange(() => applyPanelI18n());
  }
})();