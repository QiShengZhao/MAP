/* === 跨境商城（买家侧）：商品浏览 / 结算下单 / 我的订单与物流轨迹 ===
   路由：#/shop（商城）与 #/orders（我的订单）；API 走 /v1/shop/* */
const Shop = (() => {

  const money = (cents, cur = 'USD') => `${cur} ${(cents / 100).toFixed(2)}`;
  // 常用国家代码 → 中文名（结算下拉用，未知代码直接显示代码）
  const COUNTRY_ZH = {
    US: '美国', CA: '加拿大', MX: '墨西哥', GB: '英国', DE: '德国',
    FR: '法国', IT: '意大利', ES: '西班牙', NL: '荷兰', BE: '比利时',
    CH: '瑞士', AT: '奥地利', SE: '瑞典', NO: '挪威', DK: '丹麦',
    FI: '芬兰', IE: '爱尔兰', PT: '葡萄牙', PL: '波兰', AU: '澳大利亚',
    NZ: '新西兰', JP: '日本', KR: '韩国', SG: '新加坡', MY: '马来西亚',
    TH: '泰国', VN: '越南', PH: '菲律宾', ID: '印度尼西亚', IN: '印度',
    AE: '阿联酋', SA: '沙特阿拉伯', BR: '巴西', CN: '中国', HK: '中国香港',
    TW: '中国台湾',
  };
  const STATUS_ZH = {
    pending_payment: '待支付', paid: '已支付', shipped: '已发货',
    delivered: '已妥投', cancelled: '已取消', refunded: '已退款',
    in_transit: '运输中', exception: '物流异常',
  };
  const badge = s => el('span', {class: `badge ${s}`}, STATUS_ZH[s] || s);

  function show(view) {
    (view === 'orders' ? renderOrders : renderCatalog)();
  }

  /* ---------- 商城首页：商品卡片 ---------- */
  async function renderCatalog() {
    const c = $('shopContent');
    if (!c) return;
    c.innerHTML = '';
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '🛍️ 跨境商城'),
      el('span', {class: 'dim'}, '平台自营 · 全球配送 · 轨迹可查'),
      el('span', {class: 'spacer'}),
      el('a', {class: 'mini ghost', href: '#/orders',
        style: 'text-decoration:none'}, '我的订单'),
      el('button', {class: 'mini ghost', onclick: renderCatalog}, '↻ 刷新')));
    const grid = el('div', {class: 'billing-grid'});
    c.appendChild(grid);
    grid.appendChild(el('div', {class: 'skeleton'}));
    try {
      const d = await api('/shop/products');
      grid.innerHTML = '';
      if (!d.products.length) {
        grid.appendChild(el('div', {class: 'empty'}, '商城暂无上架商品'));
        return;
      }
      for (const p of d.products) {
        grid.appendChild(el('div', {class: 'card'},
          p.image_url ? el('img', {src: p.image_url, alt: p.name,
            style: 'width:100%;height:140px;object-fit:cover;border-radius:10px;margin-bottom:8px'})
            : null,
          el('h3', {}, p.name),
          p.description ? el('p', {class: 'dim'}, p.description) : null,
          el('div', {style: 'display:flex;align-items:center;gap:10px;margin-top:10px'},
            el('b', {style: 'font-size:18px'}, money(p.price_cents, p.currency)),
            el('span', {class: 'spacer'}),
            p.in_stock
              ? el('button', {class: 'mini', onclick: () => checkout(p)}, '购买')
              : el('span', {class: 'badge failed'}, '缺货'))));
      }
    } catch (e) { grid.innerHTML = ''; toast(e.message, 'error'); }
  }

  /* ---------- 结算弹窗：数量 + 地址 + 运费试算 ---------- */
  function checkout(p) {
    const qty = el('input', {type: 'number', min: '1', max: '99', value: '1',
      style: 'width:90px'});
    const inp = {};
    const mk = (key, label, ph = '', required = true) => {
      inp[key] = el('input', {type: 'text', placeholder: ph});
      return field(label + (required ? '' : '（选填）'), inp[key]);
    };
    const quoteBox = el('p', {class: 'dim'}, '填写国家后自动试算运费');

    async function quote() {
      const cc = (inp.country.value || '').trim();
      if (cc.length !== 2) { quoteBox.textContent = '选择收货国家后自动试算运费'; return; }
      try {
        const q = await api(`/shop/quote?product_id=${p.id}&country=${encodeURIComponent(cc)}&qty=${qty.value || 1}`);
        quoteBox.textContent = `运费 ${money(q.shipping_fee_cents, q.currency)}（${q.zone}）· ` +
          `小计 ${money(q.subtotal_cents, q.currency)} · 合计 ${money(q.total_cents, q.currency)}`;
      } catch (e) { quoteBox.textContent = '该地区暂不支持配送：' + e.message; }
    }
    inp.country = el('select', {onchange: quote},
      el('option', {value: ''}, '选择收货国家'));
    // 免登录拉取配送分区国家清单填充下拉
    api('/shop/zones').then(d => {
      const seen = new Set();
      for (const z of d.zones || []) for (const cc of z.countries || []) {
        const u = (cc || '').toUpperCase();
        if (u && !seen.has(u)) {
          seen.add(u);
          inp.country.appendChild(el('option', {value: u},
            `${COUNTRY_ZH[u] || u}（${u}）`));
        }
      }
    }).catch(() => {});
    qty.addEventListener('change', quote);

    openModal(`结算 — ${p.name}`, el('div', {class: 'form'},
      field('数量', qty),
      field('收货国家 *', inp.country),
      mk('name', '收件人 *'),
      mk('phone', '联系电话 *'),
      mk('state', '州 / 省'),
      mk('city', '城市 *'),
      mk('line1', '地址行 1 *', '街道门牌'),
      mk('line2', '地址行 2'),
      mk('zip', '邮编'),
      quoteBox), [
      el('button', {class: 'ghost', onclick: closeModal}, '取消'),
      el('button', {onclick: async () => {
        const address = {
          name: inp.name.value.trim(), phone: inp.phone.value.trim(),
          country: (inp.country.value || '').trim().toUpperCase(),
          state: inp.state.value.trim(), city: inp.city.value.trim(),
          line1: inp.line1.value.trim(), line2: inp.line2.value.trim(),
          zip: inp.zip.value.trim(),
        };
        if (!address.name || !address.phone || !address.country
            || !address.city || !address.line1) {
          toast('请完整填写带 * 的收货信息', 'error');
          return;
        }
        try {
          const d = await api('/shop/orders', {method: 'POST',
            body: JSON.stringify({product_id: p.id,
              qty: Math.max(1, parseInt(qty.value || '1', 10)), address})});
          closeModal();
          toast(`订单 ${d.order_no} 已创建，应付 ${money(d.total_cents)}`, 'success');
          window.open(d.checkout_url, '_blank', 'noopener');
          location.hash = '#/orders';
        } catch (e) { toast(e.message, 'error'); }
      }}, '提交订单并支付'),
    ]);
  }

  /* ---------- 我的订单 ---------- */
  async function renderOrders() {
    const c = $('ordersContent');
    if (!c) return;
    c.innerHTML = '';
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '📦 我的订单'),
      el('span', {class: 'spacer'}),
      el('a', {class: 'mini ghost', href: '#/shop',
        style: 'text-decoration:none'}, '返回商城'),
      el('button', {class: 'mini ghost', onclick: renderOrders}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);
    holder.appendChild(dataTable({columns: [], rows: null}));
    try {
      const d = await api('/shop/orders');
      holder.innerHTML = '';
      holder.appendChild(dataTable({
        empty: '暂无订单，去商城逛逛吧',
        columns: [
          {key: 'order_no', label: '订单号', render: o =>
            el('code', {title: o.order_no}, o.order_no)},
          {key: 'items', label: '商品', sortable: false, render: o =>
            (o.items || []).map(i => `${i.product_name} ×${i.qty}`).join('、') || '—'},
          {key: 'total_cents', label: '金额', render: o =>
            money(o.total_cents, o.currency)},
          {key: 'status', label: '状态', render: o => badge(o.status)},
          {key: 'created_at', label: '下单时间', render: o => fmtTime(o.created_at)},
          {key: '_act', label: '操作', sortable: false, render: o =>
            el('span', {class: 'toolbar'},
              o.status === 'pending_payment'
                ? el('button', {class: 'mini', onclick: () => resumePay(o)}, '继续支付') : null,
              o.status === 'pending_payment'
                ? el('button', {class: 'mini ghost', onclick: () => cancelOrder(o)}, '取消') : null,
              el('button', {class: 'mini ghost', onclick: () => orderDetail(o.id)}, '详情 / 物流'))},
        ],
        rows: d.orders,
      }));
    } catch (e) { holder.innerHTML = ''; toast(e.message, 'error'); }
  }

  /* ---------- 继续支付 / 取消订单 ---------- */
  async function resumePay(o) {
    try {
      const d = await api(`/shop/orders/${o.id}/pay`, {method: 'POST'});
      if (d.paid) { toast('检测到该订单已完成支付', 'success'); renderOrders(); return; }
      if (!d.checkout_url) { toast('获取收银台失败，请稍后重试', 'error'); return; }
      window.open(d.checkout_url, '_blank', 'noopener');
    } catch (e) { toast(e.message, 'error'); }
  }

  async function cancelOrder(o) {
    if (!await confirmDlg(`取消订单 ${o.order_no}？库存将自动回补。`)) return;
    try {
      await api(`/shop/orders/${o.id}/cancel`, {method: 'POST'});
      toast('订单已取消', 'success');
      renderOrders();
    } catch (e) { toast(e.message, 'error'); }
  }

  /* ---------- 订单详情 + 物流轨迹 ---------- */
  async function orderDetail(id) {
    let o;
    try { o = await api(`/shop/orders/${id}`); }
    catch (e) { toast(e.message, 'error'); return; }
    const addr = o.address || {};
    const body = el('div', {},
      el('p', {}, el('b', {}, '状态：'), badge(o.status),
        o.paid_at ? el('span', {class: 'dim'}, ` 支付于 ${fmtTime(o.paid_at)}`) : ''),
      el('p', {}, el('b', {}, '金额：'),
        `${money(o.subtotal_cents, o.currency)} + 运费 ${money(o.shipping_fee_cents, o.currency)} = ` +
        el('b', {}, money(o.total_cents, o.currency))),
      el('p', {}, el('b', {}, '收货：'),
        `${addr.name || ''} ${addr.phone || ''} · ${addr.line1 || ''} ${addr.line2 || ''}, ` +
        `${addr.city || ''} ${addr.state || ''} ${addr.zip || ''}, ${addr.country || ''}`),
      el('h4', {style: 'margin:12px 0 6px'}, '商品'),
      el('ul', {}, ...(o.items || []).map(i =>
        el('li', {}, `${i.product_name} ×${i.qty} — ${money(i.unit_price_cents * i.qty, o.currency)}`))));
    if (o.shipment) {
      const s = o.shipment;
      body.appendChild(el('h4', {style: 'margin:12px 0 6px'},
        `物流（${s.carrier || '—'} · ${s.tracking_no || '—'}）`), badge(s.status));
      body.appendChild(el('div', {style: 'margin-top:8px'},
        ...(s.events || []).map(ev => el('div', {class: 'dim',
          style: 'padding:3px 0;border-bottom:1px solid rgba(255,255,255,.05)'},
          `${fmtTime(ev.occurred_at)} · ${ev.location || ''} · ${ev.description}`))));
      if (!s.events?.length) {
        body.appendChild(el('p', {class: 'dim'}, '暂无轨迹信息，稍后刷新查看'));
      }
    } else if (o.status === 'paid') {
      body.appendChild(el('p', {class: 'dim'}, '商家尚未发货，发货后可在此查看物流轨迹'));
    }
    openModal(`订单 ${o.order_no}`, body, [
      el('button', {class: 'ghost', onclick: closeModal}, '关闭'),
    ]);
  }

  return {show};
})();
