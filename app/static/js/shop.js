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
    in_transit: '运输中', out_for_delivery: '派送中',
    exception: '物流异常', returned: '已退回',
  };
  const badge = s => el('span', {class: `badge ${s}`}, STATUS_ZH[s] || s);

  /* 配送分区仅管理端低频变更：会话内缓存，避免每次打开表单重复请求 */
  let zonesPromise = null;
  const fetchZones = () => zonesPromise ||
    (zonesPromise = api('/shop/zones')
      .catch(e => { zonesPromise = null; throw e; }));

  /* ---------- 购物车（localStorage 持久化） ---------- */
  const CART_KEY = 'shop_cart';
  const loadCart = () => {
    try { return JSON.parse(localStorage.getItem(CART_KEY)) || []; }
    catch (_) { return []; }
  };
  const saveCart = c => localStorage.setItem(CART_KEY, JSON.stringify(c));
  const cartCount = () => loadCart().reduce((s, i) => s + i.qty, 0);

  function addToCart(p) {
    const cart = loadCart();
    const hit = cart.find(i => i.product_id === p.id);
    if (hit) {
      if (hit.qty >= Math.min(99, p.stock || 99)) {
        toast('该商品已达可购上限', 'error'); return;
      }
      hit.qty += 1;
    } else {
      if (!p.in_stock) { toast('商品缺货', 'error'); return; }
      cart.push({product_id: p.id, name: p.name,
        price_cents: p.price_cents, currency: p.currency,
        qty: 1, max: Math.min(99, p.stock || 99)});
    }
    saveCart(cart);
    toast(`已加入购物车：${p.name}`, 'success');
    updateCartBtn();
  }

  function updateCartBtn() {
    const b = $('shopCartBtn');
    if (b) b.textContent = `🛒 购物车（${cartCount()}）`;
  }

  function show(view) {
    (view === 'orders' ? renderOrders : renderCatalog)();
  }

  /* ---------- 商城首页：商品卡片 ---------- */
  async function renderCatalog() {
    const c = $('shopContent');
    if (!c) return;
    c.innerHTML = '';
    const searchInp = el('input', {type: 'search', placeholder: '🔍 搜索商品',
      style: 'max-width:200px'});
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '🛍️ 跨境商城'),
      el('span', {class: 'dim'}, '平台自营 · 全球配送 · 轨迹可查'),
      el('span', {class: 'spacer'}),
      searchInp,
      el('button', {class: 'mini ghost', id: 'shopCartBtn',
        onclick: cartDlg}, `🛒 购物车（${cartCount()}）`),
      el('a', {class: 'mini ghost', href: '#/orders',
        style: 'text-decoration:none'}, '我的订单'),
      el('button', {class: 'mini ghost', onclick: renderCatalog}, '↻ 刷新')));
    const grid = el('div', {class: 'billing-grid'});
    c.appendChild(grid);
    grid.appendChild(el('div', {class: 'skeleton'}));
    const productCard = p => el('div', {class: 'card'},
      p.image_url ? el('img', {src: p.image_url, alt: p.name,
        loading: 'lazy', decoding: 'async',
        style: 'width:100%;height:140px;object-fit:cover;border-radius:10px;margin-bottom:8px'})
        : null,
      el('h3', {}, p.name),
      p.description ? el('p', {class: 'dim'}, p.description) : null,
      el('div', {style: 'display:flex;align-items:center;gap:10px;margin-top:10px'},
        el('b', {style: 'font-size:18px'}, money(p.price_cents, p.currency)),
        p.in_stock && p.stock <= 5
          ? el('span', {class: 'badge pending_payment'}, `仅剩 ${p.stock} 件`)
          : null,
        el('span', {class: 'spacer'}),
        p.in_stock
          ? el('span', {style: 'display:flex;gap:6px'},
              el('button', {class: 'mini', onclick: () => checkout(p)}, '购买'),
              el('button', {class: 'mini ghost',
                onclick: () => addToCart(p)}, '加入购物车'))
          : el('span', {class: 'badge failed'}, '缺货')));
    const fillGrid = list => {
      grid.innerHTML = '';
      if (!list.length) {
        grid.appendChild(el('div', {class: 'empty'},
          searchInp.value.trim() ? '没有匹配的商品' : '商城暂无上架商品'));
        return;
      }
      for (const p of list) grid.appendChild(productCard(p));
    };
    try {
      const d = await api('/shop/products');
      const all = d.products || [];
      searchInp.addEventListener('input', () => {
        const kw = searchInp.value.trim().toLowerCase();
        fillGrid(!kw ? all : all.filter(p =>
          (p.name || '').toLowerCase().includes(kw) ||
          (p.description || '').toLowerCase().includes(kw)));
      });
      fillGrid(all);
    } catch (e) { grid.innerHTML = ''; toast(e.message, 'error'); }
  }

  /* ---------- 收货地址表单（单商品结算 / 购物车结算共用） ---------- */
  function addrForm(inp, onCountry) {
    const mk = (key, label, ph = '', required = true) => {
      inp[key] = el('input', {type: 'text', placeholder: ph});
      return field(label + (required ? '' : '（选填）'), inp[key]);
    };
    inp.country = el('select', {onchange: onCountry},
      el('option', {value: ''}, '选择收货国家'));
    // 免登录拉取配送分区国家清单填充下拉（会话内缓存）
    fetchZones().then(d => {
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
    return [
      field('收货国家 *', inp.country),
      mk('name', '收件人 *'),
      mk('phone', '联系电话 *'),
      mk('state', '州 / 省'),
      mk('city', '城市 *'),
      mk('line1', '地址行 1 *', '街道门牌'),
      mk('line2', '地址行 2'),
      mk('zip', '邮编'),
    ];
  }
  const addrValue = inp => ({
    name: inp.name.value.trim(), phone: inp.phone.value.trim(),
    country: (inp.country.value || '').trim().toUpperCase(),
    state: inp.state.value.trim(), city: inp.city.value.trim(),
    line1: inp.line1.value.trim(), line2: inp.line2.value.trim(),
    zip: inp.zip.value.trim(),
  });

  /* ---------- 地址簿 ---------- */
  let addrCache = [];

  function addrPicker(inp, onCountry) {
    const sel = el('select', {},
      el('option', {value: ''}, '从地址簿选择（可选）'));
    const fill = a => {
      inp.name.value = a.name; inp.phone.value = a.phone;
      inp.country.value = a.country; inp.state.value = a.state || '';
      inp.city.value = a.city; inp.line1.value = a.line1;
      inp.line2.value = a.line2 || ''; inp.zip.value = a.zip || '';
      if (onCountry) onCountry();
    };
    api('/shop/addresses').then(d => {
      addrCache = d.addresses || [];
      for (const a of addrCache) {
        sel.appendChild(el('option', {value: a.id},
          `${a.name} · ${a.city || ''} ${a.country || ''}` +
          (a.is_default ? '（默认）' : '')));
      }
      // 有默认地址且表单还没填写时自动带入，减少一次手动选择
      const def = addrCache.find(a => a.is_default);
      if (def && !inp.name.value.trim()) { sel.value = def.id; fill(def); }
    }).catch(() => {});
    sel.addEventListener('change', () => {
      const a = addrCache.find(x => x.id === sel.value);
      if (a) fill(a);
    });
    return field('地址簿', sel);
  }

  async function addrBookDlg() {
    let addrs = [];
    try { addrs = (await api('/shop/addresses')).addresses || []; }
    catch (e) { toast(e.message, 'error'); return; }
    const list = el('div', {});
    if (!addrs.length) list.appendChild(el('p', {class: 'dim'}, '暂无保存的地址'));
    for (const a of addrs) {
      list.appendChild(el('div', {style: 'display:flex;gap:8px;align-items:center;' +
        'padding:6px 0;border-bottom:1px solid rgba(255,255,255,.06)'},
        el('b', {}, a.name),
        a.is_default ? el('span', {class: 'badge'}, '默认') : null,
        el('span', {class: 'dim', style: 'flex:1'},
          `${a.line1} ${a.line2 || ''}, ${a.city} ${a.state || ''}, ${a.country}`),
        el('button', {class: 'mini ghost',
          onclick: () => { closeModal(); addrFormDlg(a); }}, '编辑'),
        el('button', {class: 'mini danger', onclick: async () => {
          if (!await confirmDlg(`删除地址「${a.name}」？`)) return;
          try {
            await api(`/shop/addresses/${a.id}`, {method: 'DELETE'});
            toast('地址已删除', 'success');
            closeModal(); addrBookDlg();
          } catch (e) { toast(e.message, 'error'); }
        }}, '删除')));
    }
    openModal('📇 我的地址簿', el('div', {}, list,
      el('div', {class: 'toolbar', style: 'margin-top:12px'},
        el('button', {class: 'mini', onclick: addrFormDlg}, '+ 新增地址'))), [
      el('button', {class: 'ghost', onclick: closeModal}, '关闭'),
    ]);
  }

  function addrFormDlg(a) {
    const inp = {};
    const defCb = el('input', {type: 'checkbox', checked: !!(a && a.is_default)});
    const fields = addrForm(inp, null);
    openModal(a ? '编辑地址' : '新增收货地址', el('div', {class: 'form'},
      ...fields, field('设为默认', defCb)), [
      el('button', {class: 'ghost', onclick: () => { closeModal(); addrBookDlg(); }}, '返回'),
      el('button', {onclick: async () => {
        const address = addrValue(inp);
        if (!address.name || !address.country || !address.city || !address.line1) {
          toast('请完整填写带 * 的字段', 'error'); return;
        }
        try {
          await api(a ? `/shop/addresses/${a.id}` : '/shop/addresses',
            {method: a ? 'PUT' : 'POST',
             body: JSON.stringify({...address, is_default: defCb.checked})});
          toast('地址已保存', 'success');
          closeModal(); addrBookDlg();
        } catch (e) { toast(e.message, 'error'); }
      }}, '保存'),
    ]);
    if (a) {
      setTimeout(() => {
        inp.name.value = a.name; inp.phone.value = a.phone || '';
        inp.country.value = a.country; inp.state.value = a.state || '';
        inp.city.value = a.city; inp.line1.value = a.line1;
        inp.line2.value = a.line2 || ''; inp.zip.value = a.zip || '';
      }, 0);
    }
  }

  /* ---------- 优惠券输入框（结算弹窗共用） ---------- */
  function couponField(state) {
    const box = el('span', {style: 'display:flex;gap:6px;align-items:center'});
    const inp = el('input', {type: 'text', placeholder: '优惠码（可选）',
      style: 'flex:1'});
    state.inp = inp;
    box.append(inp, el('button', {class: 'mini ghost', onclick: async () => {
      const code = inp.value.trim();
      if (!code) { state.msg.textContent = '请输入优惠码'; return; }
      try {
        const r = await api('/shop/coupons/validate', {method: 'POST',
          body: JSON.stringify({code, subtotal_cents: state.subtotal})});
        if (r.ok) {
          state.discount = r.discount_cents;
          state.msg.textContent = `✓ 已优惠 ${money(r.discount_cents)}`;
        } else {
          state.discount = 0;
          state.msg.textContent = '✗ ' + r.message;
        }
      } catch (e) { state.msg.textContent = '✗ ' + e.message; }
    }}, '应用'));
    state.msg = el('span', {class: 'dim', style: 'font-size:12px'}, '');
    return field('优惠券', el('div', {}, box, state.msg),
      '仅实体商品订单可用；下单时会重新校验');
  }

  /* ---------- 结算弹窗：数量 + 地址 + 运费试算 ---------- */
  function checkout(p) {
    const qty = el('input', {type: 'number', min: '1', max: '99', value: '1',
      style: 'width:90px'});
    const inp = {};
    const cpState = {subtotal: p.price_cents, discount: 0};
    const saveAddrCb = el('input', {type: 'checkbox'});
    const quoteBox = el('p', {class: 'dim'}, '填写国家后自动试算运费');

    async function quote() {
      const cc = (inp.country.value || '').trim();
      const n = Math.max(1, parseInt(qty.value || '1', 10));
      cpState.subtotal = p.price_cents * n;
      if (cc.length !== 2) { quoteBox.textContent = '选择收货国家后自动试算运费'; return; }
      try {
        const q = await api(`/shop/quote?product_id=${p.id}&country=${encodeURIComponent(cc)}&qty=${n}`);
        quoteBox.textContent = `运费 ${money(q.shipping_fee_cents, q.currency)}（${q.zone}）· ` +
          `小计 ${money(q.subtotal_cents, q.currency)} · 合计 ${money(q.total_cents, q.currency)}` +
          (cpState.discount ? ` · 优惠券 −${money(cpState.discount)}` : '');
      } catch (e) { quoteBox.textContent = '该地区暂不支持配送：' + e.message; }
    }
    qty.addEventListener('change', quote);

    openModal(`结算 — ${p.name}`, el('div', {class: 'form'},
      field('数量', qty),
      addrPicker(inp, quote),
      ...addrForm(inp, quote),
      couponField(cpState),
      field('保存到地址簿', saveAddrCb),
      quoteBox), [
      el('button', {class: 'ghost', onclick: closeModal}, '取消'),
      el('button', {onclick: async () => {
        const address = addrValue(inp);
        if (!address.name || !address.phone || !address.country
            || !address.city || !address.line1) {
          toast('请完整填写带 * 的收货信息', 'error');
          return;
        }
        try {
          const d = await api('/shop/orders', {method: 'POST',
            body: JSON.stringify({product_id: p.id,
              qty: Math.max(1, parseInt(qty.value || '1', 10)), address,
              coupon_code: (cpState.inp.value || '').trim() || null})});
          if (saveAddrCb.checked) {
            api('/shop/addresses', {method: 'POST',
              body: JSON.stringify(address)}).catch(() => {});
          }
          closeModal();
          toast(`订单 ${d.order_no} 已创建，应付 ${money(d.total_cents)}`, 'success');
          window.open(d.checkout_url, '_blank', 'noopener');
          location.hash = '#/orders';
        } catch (e) { toast(e.message, 'error'); }
      }}, '提交订单并支付'),
    ]);
  }

  /* ---------- 购物车弹窗 ---------- */
  function cartDlg() {
    const cart = loadCart();
    if (!cart.length) { toast('购物车是空的，先去商城挑选商品吧', 'error'); return; }
    const subtotal = cart.reduce((s, i) => s + i.price_cents * i.qty, 0);
    const rows = cart.map(i =>
      el('div', {style: 'display:flex;align-items:center;gap:8px;padding:6px 0;' +
        'border-bottom:1px solid rgba(255,255,255,.06)'},
        el('span', {style: 'flex:1'}, i.name),
        el('span', {class: 'dim'}, money(i.price_cents, i.currency)),
        el('button', {class: 'mini ghost',
          onclick: () => chQty(i.product_id, -1)}, '−'),
        el('span', {style: 'min-width:24px;text-align:center'}, String(i.qty)),
        el('button', {class: 'mini ghost',
          onclick: () => chQty(i.product_id, 1)}, '+'),
        el('button', {class: 'mini danger',
          onclick: () => rmItem(i.product_id)}, '删除')));
    openModal(`🛒 购物车（${cartCount()} 件）`, el('div', {},
      ...rows,
      el('p', {style: 'margin-top:10px;text-align:right'},
        '商品小计：', el('b', {}, money(subtotal))),
      el('p', {class: 'dim'}, '运费在结算时按收货国家试算；多件合并只收一份首件运费')),
      [
        el('button', {class: 'ghost', onclick: closeModal}, '继续购物'),
        el('button', {onclick: checkoutCart}, '去结算'),
      ]);
  }

  function chQty(pid, d) {
    const cart = loadCart();
    const hit = cart.find(i => i.product_id === pid);
    if (!hit) return;
    hit.qty = Math.min(hit.max || 99, Math.max(1, hit.qty + d));
    saveCart(cart);
    closeModal(); cartDlg(); updateCartBtn();
  }

  function rmItem(pid) {
    saveCart(loadCart().filter(i => i.product_id !== pid));
    closeModal();
    if (cartCount()) cartDlg();
    updateCartBtn();
  }

  /* ---------- 购物车合并结算 ---------- */
  function checkoutCart() {
    const cart = loadCart();
    if (!cart.length) { toast('购物车是空的', 'error'); return; }
    closeModal();
    const inp = {};
    const cpState = {
      subtotal: cart.reduce((s, i) => s + i.price_cents * i.qty, 0),
      discount: 0};
    const saveAddrCb = el('input', {type: 'checkbox'});
    const quoteBox = el('p', {class: 'dim'}, '选择国家后自动试算运费');
    const itemsParam = () =>
      cart.map(i => `${i.product_id}:${i.qty}`).join(',');

    async function quote() {
      const cc = (inp.country.value || '').trim();
      if (cc.length !== 2) { quoteBox.textContent = '选择收货国家后自动试算运费'; return; }
      try {
        const q = await api(`/shop/quote?country=${encodeURIComponent(cc)}` +
          `&items=${encodeURIComponent(itemsParam())}`);
        quoteBox.textContent = `运费 ${money(q.shipping_fee_cents, q.currency)}（${q.zone}）· ` +
          `小计 ${money(q.subtotal_cents, q.currency)} · 合计 ${money(q.total_cents, q.currency)}` +
          (cpState.discount ? ` · 优惠券 −${money(cpState.discount)}` : '');
      } catch (e) { quoteBox.textContent = '该地区暂不支持配送（或商品分区冲突）：' + e.message; }
    }

    openModal('购物车结算', el('div', {class: 'form'},
      el('p', {class: 'dim'},
        cart.map(i => `${i.name} ×${i.qty}`).join('、')),
      addrPicker(inp, quote),
      ...addrForm(inp, quote),
      couponField(cpState),
      field('保存到地址簿', saveAddrCb),
      quoteBox), [
      el('button', {class: 'ghost', onclick: closeModal}, '取消'),
      el('button', {onclick: async () => {
        const address = addrValue(inp);
        if (!address.name || !address.phone || !address.country
            || !address.city || !address.line1) {
          toast('请完整填写带 * 的收货信息', 'error');
          return;
        }
        try {
          const d = await api('/shop/orders', {method: 'POST',
            body: JSON.stringify({
              items: cart.map(i => ({product_id: i.product_id, qty: i.qty})),
              address,
              coupon_code: (cpState.inp.value || '').trim() || null})});
          if (saveAddrCb.checked) {
            api('/shop/addresses', {method: 'POST',
              body: JSON.stringify(address)}).catch(() => {});
          }
          saveCart([]); updateCartBtn();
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
    const orderStatusSel = el('select', {},
      el('option', {value: ''}, '全部状态'),
      ...['pending_payment', 'paid', 'shipped', 'delivered',
          'cancelled', 'refunded'].map(s =>
        el('option', {value: s}, STATUS_ZH[s])));
    const shipmentStatusSel = el('select', {},
      el('option', {value: ''}, '全部物流'),
      ...['shipped', 'in_transit', 'out_for_delivery', 'delivered',
          'exception', 'returned'].map(s =>
        el('option', {value: s}, STATUS_ZH[s])));
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '📦 我的订单'),
      el('span', {class: 'spacer'}),
      orderStatusSel, shipmentStatusSel,
      el('button', {class: 'mini ghost', onclick: addrBookDlg}, '📇 地址簿'),
      el('a', {class: 'mini ghost', href: '#/shop',
        style: 'text-decoration:none'}, '返回商城'),
      el('button', {class: 'mini ghost', onclick: renderOrders}, '↻ 刷新')));
    const holder = el('div', {});
    c.appendChild(holder);
    holder.appendChild(dataTable({columns: [], rows: null}));
    const buildTable = rows => dataTable({
      empty: orderStatusSel.value || shipmentStatusSel.value
        ? '该筛选条件下暂无订单' : '暂无订单，去商城逛逛吧',
      columns: [
        {key: 'order_no', label: '订单号', render: o =>
          el('code', {title: o.order_no}, o.order_no)},
        {key: 'items', label: '商品', sortable: false, render: o =>
          (o.items || []).map(i => `${i.product_name} ×${i.qty}`).join('、') || '—'},
        {key: 'total_cents', label: '金额', render: o =>
          money(o.total_cents, o.currency)},
        {key: 'status', label: '状态', render: o => el('span', {},
          badge(o.status),
          o.shipment_status
            ? el('span', {class: 'dim', style: 'margin-left:4px'},
                '物流：', badge(o.shipment_status))
            : null,
          o.refund_request ? el('span', {class: 'badge failed',
            style: 'margin-left:4px'},
            {pending: '售后审批中', approved: '售后已退款',
             rejected: '售后已拒绝', withdrawn: '售后已撤销'
            }[o.refund_request] || o.refund_request)
            : null)},
        {key: 'created_at', label: '下单时间', render: o => fmtTime(o.created_at)},
        {key: '_act', label: '操作', sortable: false, render: o =>
          el('span', {class: 'toolbar'},
            o.status === 'pending_payment'
              ? el('button', {class: 'mini', onclick: () => resumePay(o)}, '继续支付') : null,
            o.status === 'pending_payment'
              ? el('button', {class: 'mini ghost', onclick: () => cancelOrder(o)}, '取消') : null,
            o.status === 'shipped'
              ? el('button', {class: 'mini', onclick: () => confirmReceipt(o)}, '确认收货') : null,
            o.status === 'paid' && o.refund_request !== 'pending'
              ? el('button', {class: 'mini danger', onclick: () => requestRefund(o)}, '申请退款') : null,
            o.refund_request === 'pending'
              ? el('button', {class: 'mini ghost', onclick: () => cancelRefund(o)}, '撤销退款') : null,
            el('button', {class: 'mini ghost', onclick: () => orderDetail(o.id)}, '详情 / 物流'))},
      ],
      rows,
    });
    try {
      const d = await api('/shop/orders');
      const all = d.orders || [];
      const refresh = () => {
        holder.innerHTML = '';
        const orderStatus = orderStatusSel.value;
        const shipmentStatus = shipmentStatusSel.value;
        const orderRows = orderStatus
          ? all.filter(o => o.status === orderStatus) : all;
        const rows = shipmentStatus
          ? orderRows.filter(o => o.shipment_status === shipmentStatus)
          : orderRows;
        holder.appendChild(buildTable(rows));
      };
      orderStatusSel.addEventListener('change', refresh);
      shipmentStatusSel.addEventListener('change', refresh);
      refresh();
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

  /* ---------- 确认收货 / 申请退款 ---------- */
  async function confirmReceipt(o) {
    if (!await confirmDlg(`确认收到订单 ${o.order_no} 的商品？`)) return;
    try {
      await api(`/shop/orders/${o.id}/confirm-receipt`, {method: 'POST'});
      toast('已确认收货，感谢购买', 'success');
      renderOrders();
    } catch (e) { toast(e.message, 'error'); }
  }

  async function cancelRefund(o) {
    if (!await confirmDlg(`撤销订单 ${o.order_no} 的退款申请？撤销后可重新发起。`)) return;
    try {
      await api(`/shop/orders/${o.id}/refund-request/cancel`, {method: 'POST'});
      toast('退款申请已撤销', 'success');
      renderOrders();
    } catch (e) { toast(e.message, 'error'); }
  }

  async function requestRefund(o) {
    const reason = await promptDlg(`申请退款 — ${o.order_no}（${money(o.total_cents, o.currency)}）\n退款将原路退回，未发货订单审批通过后自动回补库存。\n请填写退款理由：`);
    if (reason === null) return;
    try {
      await api(`/shop/orders/${o.id}/refund-request`, {method: 'POST',
        body: JSON.stringify({reason})});
      toast('退款申请已提交，请等待平台审批', 'success');
      renderOrders();
    } catch (e) { toast(e.message, 'error'); }
  }

  function promptDlg(title, def = '') {
    return new Promise(resolve => {
      const inp = el('input', {type: 'text', value: def,
        placeholder: '如：不想要了 / 地址填错'});
      openModal(title, el('div', {class: 'form'}, inp), [
        el('button', {class: 'ghost', onclick: () => { closeModal(); resolve(null); }}, '取消'),
        el('button', {onclick: () => { closeModal(); resolve(inp.value.trim()); }}, '提交'),
      ]);
    });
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
        `${money(o.subtotal_cents, o.currency)} + 运费 ${money(o.shipping_fee_cents, o.currency)}` +
        (o.discount_cents ? ` − 优惠 ${money(o.discount_cents, o.currency)}（${o.coupon_code || ''}）` : '') +
        ' = ' + el('b', {}, money(o.total_cents, o.currency))),
      el('p', {}, el('b', {}, '收货：'),
        `${addr.name || ''} ${addr.phone || ''} · ${addr.line1 || ''} ${addr.line2 || ''}, ` +
        `${addr.city || ''} ${addr.state || ''} ${addr.zip || ''}, ${addr.country || ''}`),
      el('h4', {style: 'margin:12px 0 6px'}, '商品'),
      el('ul', {}, ...(o.items || []).map(i =>
        el('li', {}, `${i.product_name} ×${i.qty} — ${money(i.unit_price_cents * i.qty, o.currency)}`))));
    if (o.shipment) {
      const s = o.shipment;
      body.appendChild(el('h4', {style: 'margin:12px 0 6px'},
        `物流（${s.carrier || '—'} · ${s.tracking_no || '—'}）`, badge(s.status)));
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
    const actions = [el('button', {class: 'ghost', onclick: closeModal}, '关闭')];
    if (o.status === 'shipped') {
      actions.unshift(el('button', {onclick: async () => {
        try {
          await api(`/shop/orders/${o.id}/confirm-receipt`, {method: 'POST'});
          toast('已确认收货', 'success');
          closeModal(); renderOrders();
        } catch (e) { toast(e.message, 'error'); }
      }}, '确认收货'));
    }
    if (o.status === 'paid' && o.refund_request !== 'pending') {
      actions.unshift(el('button', {class: 'danger', onclick: async () => {
        closeModal(); requestRefund(o);
      }}, '申请退款'));
    }
    if (o.refund_request === 'pending') {
      actions.unshift(el('button', {class: 'ghost', onclick: async () => {
        closeModal(); cancelRefund(o);
      }}, '撤销退款申请'));
    }
    openModal(`订单 ${o.order_no}`, body, actions);
  }

  return {show};
})();
