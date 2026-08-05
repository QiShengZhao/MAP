/* === 跨境商城（买家侧）：商品浏览 / 结算下单 / 我的订单与物流轨迹 ===
   路由：#/shop（商城）与 #/orders（我的订单）；API 走 /v1/shop/*
   文案全部走 I18n；金额 / 日期 / 国家名交给 Intl 按当前语种渲染。 */
const Shop = (() => {

  const money = (cents, cur = 'USD') => I18n.money(cents, cur);
  const when = iso => I18n.dateTime(iso);
  const ORDER_STATUSES = ['pending_payment', 'paid', 'shipped', 'delivered',
                          'cancelled', 'refunded'];
  const SHIPMENT_STATUSES = ['shipped', 'in_transit', 'out_for_delivery',
                             'delivered', 'exception', 'returned'];
  const REFUND_LABEL = {pending: 'refund.pending', approved: 'refund.approved',
                        rejected: 'refund.rejected',
                        withdrawn: 'refund.withdrawn'};
  const statusText = s => t(`status.${s}`) === `status.${s}` ? s : t(`status.${s}`);
  const badge = s => el('span', {class: `badge ${s}`}, statusText(s));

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
        toast(t('cart.maxReached'), 'error'); return;
      }
      hit.qty += 1;
    } else {
      if (!p.in_stock) { toast(t('cart.outOfStock'), 'error'); return; }
      cart.push({product_id: p.id, name: p.name,
        price_cents: p.price_cents, currency: p.currency,
        qty: 1, max: Math.min(99, p.stock || 99)});
    }
    saveCart(cart);
    toast(t('cart.added', {name: p.name}), 'success');
    updateCartBtn();
  }

  function updateCartBtn() {
    const b = $('shopCartBtn');
    if (b) b.textContent = `🛒 ${t('cart.button', {n: cartCount()})}`;
  }

  function show(view) {
    (view === 'orders' ? renderOrders : renderCatalog)();
  }

  /* ---------- 商城首页：商品卡片 ---------- */
  async function renderCatalog() {
    const c = $('shopContent');
    if (!c) return;
    c.innerHTML = '';
    const searchInp = el('input', {type: 'search',
      placeholder: '🔍 ' + t('catalog.search'), style: 'max-width:200px'});
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '🛍️ ' + t('catalog.title')),
      el('span', {class: 'dim'}, t('catalog.subtitle')),
      el('span', {class: 'spacer'}),
      searchInp,
      el('button', {class: 'mini ghost', id: 'shopCartBtn',
        onclick: cartDlg}, `🛒 ${t('cart.button', {n: cartCount()})}`),
      el('a', {class: 'mini ghost', href: '#/orders',
        style: 'text-decoration:none'}, t('nav.orders')),
      el('button', {class: 'mini ghost', onclick: renderCatalog},
        '↻ ' + t('common.refresh'))));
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
          ? el('span', {class: 'badge pending_payment'},
              t('catalog.lowStock', {n: p.stock}))
          : null,
        el('span', {class: 'spacer'}),
        p.in_stock
          ? el('span', {style: 'display:flex;gap:6px'},
              el('button', {class: 'mini', onclick: () => checkout(p)},
                t('catalog.buy')),
              el('button', {class: 'mini ghost',
                onclick: () => addToCart(p)}, t('catalog.addToCart')))
          : el('span', {class: 'badge failed'}, t('catalog.outOfStock'))));
    const fillGrid = list => {
      grid.innerHTML = '';
      if (!list.length) {
        grid.appendChild(el('div', {class: 'empty'},
          searchInp.value.trim() ? t('catalog.noMatch') : t('catalog.empty')));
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
    const mk = (key, labelKey, ph = '', required = true) => {
      inp[key] = el('input', {type: 'text', placeholder: ph});
      const label = t(labelKey) + (required ? ' *' : ' ' + t('common.optional'));
      return field(label, inp[key]);
    };
    inp.country = el('select', {onchange: onCountry},
      el('option', {value: ''}, t('addr.countryPick')));
    // 免登录拉取配送分区国家清单填充下拉（会话内缓存），国家名按当前语种显示
    fetchZones().then(d => {
      const seen = new Set();
      const opts = [];
      for (const z of d.zones || []) for (const cc of z.countries || []) {
        const u = (cc || '').toUpperCase();
        if (u && !seen.has(u)) {
          seen.add(u);
          opts.push({code: u, label: `${I18n.country(u)} (${u})`});
        }
      }
      opts.sort((a, b) => a.label.localeCompare(b.label, I18n.locale()));
      for (const o of opts) {
        inp.country.appendChild(el('option', {value: o.code}, o.label));
      }
    }).catch(() => {});
    return [
      field(t('addr.country') + ' *', inp.country),
      mk('name', 'addr.name'),
      mk('phone', 'addr.phone'),
      mk('state', 'addr.state', '', false),
      mk('city', 'addr.city'),
      mk('line1', 'addr.line1', t('addr.line1Hint')),
      mk('line2', 'addr.line2', '', false),
      mk('zip', 'addr.zip', '', false),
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
      el('option', {value: ''}, t('addr.bookPick')));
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
          `${a.name} · ${a.city || ''} ${I18n.country(a.country)}` +
          (a.is_default ? ` (${t('common.default')})` : '')));
      }
      // 有默认地址且表单还没填写时自动带入，减少一次手动选择
      const def = addrCache.find(a => a.is_default);
      if (def && !inp.name.value.trim()) { sel.value = def.id; fill(def); }
    }).catch(() => {});
    sel.addEventListener('change', () => {
      const a = addrCache.find(x => x.id === sel.value);
      if (a) fill(a);
    });
    return field(t('addr.book'), sel);
  }

  async function addrBookDlg() {
    let addrs = [];
    try { addrs = (await api('/shop/addresses')).addresses || []; }
    catch (e) { toast(e.message, 'error'); return; }
    const list = el('div', {});
    if (!addrs.length) {
      list.appendChild(el('p', {class: 'dim'}, t('addr.bookEmpty')));
    }
    for (const a of addrs) {
      list.appendChild(el('div', {style: 'display:flex;gap:8px;align-items:center;' +
        'padding:6px 0;border-bottom:1px solid rgba(255,255,255,.06)'},
        el('b', {}, a.name),
        a.is_default ? el('span', {class: 'badge'}, t('common.default')) : null,
        el('span', {class: 'dim', style: 'flex:1'},
          `${a.line1} ${a.line2 || ''}, ${a.city} ${a.state || ''}, ` +
          I18n.country(a.country)),
        el('button', {class: 'mini ghost',
          onclick: () => { closeModal(); addrFormDlg(a); }}, t('common.edit')),
        el('button', {class: 'mini danger', onclick: async () => {
          if (!await confirmDlg(t('addr.deleteConfirm', {name: a.name}))) return;
          try {
            await api(`/shop/addresses/${a.id}`, {method: 'DELETE'});
            toast(t('addr.deleted'), 'success');
            closeModal(); addrBookDlg();
          } catch (e) { toast(e.message, 'error'); }
        }}, t('common.delete'))));
    }
    openModal('📇 ' + t('addr.bookTitle'), el('div', {}, list,
      el('div', {class: 'toolbar', style: 'margin-top:12px'},
        el('button', {class: 'mini', onclick: () => addrFormDlg()},
          '+ ' + t('addr.add')))), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.close')),
    ]);
  }

  function addrFormDlg(a) {
    const inp = {};
    const defCb = el('input', {type: 'checkbox', checked: !!(a && a.is_default)});
    const fields = addrForm(inp, null);
    openModal(a ? t('addr.editTitle') : t('addr.addTitle'),
      el('div', {class: 'form'}, ...fields, field(t('addr.setDefault'), defCb)), [
      el('button', {class: 'ghost',
        onclick: () => { closeModal(); addrBookDlg(); }}, t('common.back')),
      el('button', {onclick: async () => {
        const address = addrValue(inp);
        if (!address.name || !address.country || !address.city || !address.line1) {
          toast(t('addr.requiredFields'), 'error'); return;
        }
        try {
          await api(a ? `/shop/addresses/${a.id}` : '/shop/addresses',
            {method: a ? 'PUT' : 'POST',
             body: JSON.stringify({...address, is_default: defCb.checked})});
          toast(t('addr.saved'), 'success');
          closeModal(); addrBookDlg();
        } catch (e) { toast(e.message, 'error'); }
      }}, t('common.save')),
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
    const inp = el('input', {type: 'text', placeholder: t('coupon.placeholder'),
      style: 'flex:1'});
    state.inp = inp;
    box.append(inp, el('button', {class: 'mini ghost', onclick: async () => {
      const code = inp.value.trim();
      if (!code) { state.msg.textContent = t('coupon.needCode'); return; }
      try {
        const r = await api('/shop/coupons/validate', {method: 'POST',
          body: JSON.stringify({code, subtotal_cents: state.subtotal})});
        if (r.ok) {
          state.discount = r.discount_cents;
          state.msg.textContent = t('coupon.applied',
            {amount: money(r.discount_cents, state.currency)});
        } else {
          state.discount = 0;
          state.msg.textContent = '✗ ' + r.message;
        }
      } catch (e) { state.msg.textContent = '✗ ' + e.message; }
    }}, t('common.apply')));
    state.msg = el('span', {class: 'dim', style: 'font-size:12px'}, '');
    return field(t('coupon.label'), el('div', {}, box, state.msg),
      t('coupon.hint'));
  }

  /** 运费试算结果文案（单品与购物车共用），含税费与关税明细。 */
  function quoteText(q, discount) {
    const cur = q.currency;
    let s = t('checkout.quote', {
      fee: money(q.shipping_fee_cents, cur), zone: q.zone,
      subtotal: money(q.subtotal_cents, cur),
      total: money(q.total_cents, cur),
    });
    if (discount) {
      s += t('checkout.quoteDiscount', {amount: money(discount, cur)});
    }
    const tx = q.tax || {};
    if (tx.tax_cents && tx.collected) {
      // 含税报价下税额已在商品价里，措辞需区分，避免被当成额外加收
      s += t(tx.tax_included_in_price ? 'checkout.taxIncluded' : 'checkout.tax',
        {amount: money(tx.tax_cents, cur)});
    }
    if (tx.duty_cents && tx.collected) {
      s += t('checkout.duty', {amount: money(tx.duty_cents, cur)});
    }
    return s;
  }

  /** DDU 订单需明确告知买家收货时还要付关税，否则会有拒收纠纷。 */
  function dutyNotice(q) {
    const tx = q.tax || {};
    if (!tx.rate_bps && !tx.duty_rate_bps) return '';
    return tx.collected
      ? t('checkout.dutyPrepaid')
      : t('checkout.dutyOnDelivery',
          {amount: money(tx.due_on_delivery_cents || 0, q.currency)});
  }

  /* ---------- 结算弹窗：数量 + 地址 + 运费试算 ---------- */
  function checkout(p) {
    const qty = el('input', {type: 'number', min: '1', max: '99', value: '1',
      style: 'width:90px'});
    const inp = {};
    const cpState = {subtotal: p.price_cents, discount: 0,
                     currency: p.currency};
    const saveAddrCb = el('input', {type: 'checkbox'});
    const quoteBox = el('p', {class: 'dim'}, t('checkout.quoteHint'));
    // 关税提示单独一行：DDU 下必须让买家知道收货还要付钱
    const dutyBox = el('p', {class: 'dim',
      style: 'font-size:12px;opacity:.85'}, '');

    async function quote() {
      const cc = (inp.country.value || '').trim();
      const n = Math.max(1, parseInt(qty.value || '1', 10));
      cpState.subtotal = p.price_cents * n;
      if (cc.length !== 2) { quoteBox.textContent = t('checkout.quoteHint'); return; }
      try {
        const q = await api(`/shop/quote?product_id=${p.id}&country=${encodeURIComponent(cc)}&qty=${n}`);
        quoteBox.textContent = quoteText(q, cpState.discount);
        dutyBox.textContent = dutyNotice(q);
      } catch (e) {
        quoteBox.textContent = t('checkout.unavailable', {error: e.message});
      }
    }
    qty.addEventListener('change', quote);

    openModal(t('checkout.title', {name: p.name}), el('div', {class: 'form'},
      field(t('checkout.qty'), qty),
      addrPicker(inp, quote),
      ...addrForm(inp, quote),
      couponField(cpState),
      field(t('addr.saveToBook'), saveAddrCb),
      quoteBox, dutyBox), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.cancel')),
      el('button', {onclick: async () => {
        const address = addrValue(inp);
        if (!address.name || !address.phone || !address.country
            || !address.city || !address.line1) {
          toast(t('addr.requiredShipping'), 'error');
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
          toast(t('checkout.created', {orderNo: d.order_no,
            amount: money(d.total_cents, p.currency)}), 'success');
          window.open(d.checkout_url, '_blank', 'noopener');
          location.hash = '#/orders';
        } catch (e) { toast(e.message, 'error'); }
      }}, t('checkout.submit')),
    ]);
  }

  /* ---------- 购物车弹窗 ---------- */
  function cartDlg() {
    const cart = loadCart();
    if (!cart.length) { toast(t('cart.empty'), 'error'); return; }
    const cur = cart[0].currency;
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
          onclick: () => rmItem(i.product_id)}, t('common.delete'))));
    openModal(`🛒 ${t('cart.title', {n: cartCount()})}`, el('div', {},
      ...rows,
      el('p', {style: 'margin-top:10px;text-align:right'},
        t('cart.subtotal') + ' ', el('b', {}, money(subtotal, cur))),
      el('p', {class: 'dim'}, t('cart.shippingNote'))),
      [
        el('button', {class: 'ghost', onclick: closeModal},
          t('cart.keepShopping')),
        el('button', {onclick: checkoutCart}, t('cart.checkout')),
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
    if (!cart.length) { toast(t('cart.emptyShort'), 'error'); return; }
    closeModal();
    const inp = {};
    const cpState = {
      subtotal: cart.reduce((s, i) => s + i.price_cents * i.qty, 0),
      discount: 0, currency: cart[0].currency};
    const saveAddrCb = el('input', {type: 'checkbox'});
    const quoteBox = el('p', {class: 'dim'}, t('checkout.quoteHint'));
    // 关税提示单独一行：DDU 下必须让买家知道收货还要付钱
    const dutyBox = el('p', {class: 'dim',
      style: 'font-size:12px;opacity:.85'}, '');
    const itemsParam = () =>
      cart.map(i => `${i.product_id}:${i.qty}`).join(',');

    async function quote() {
      const cc = (inp.country.value || '').trim();
      if (cc.length !== 2) { quoteBox.textContent = t('checkout.quoteHint'); return; }
      try {
        const q = await api(`/shop/quote?country=${encodeURIComponent(cc)}` +
          `&items=${encodeURIComponent(itemsParam())}`);
        quoteBox.textContent = quoteText(q, cpState.discount);
        dutyBox.textContent = dutyNotice(q);
      } catch (e) {
        quoteBox.textContent = t('checkout.unavailableCart', {error: e.message});
      }
    }

    openModal(t('cart.checkoutTitle'), el('div', {class: 'form'},
      el('p', {class: 'dim'},
        cart.map(i => `${i.name} ×${i.qty}`).join(' · ')),
      addrPicker(inp, quote),
      ...addrForm(inp, quote),
      couponField(cpState),
      field(t('addr.saveToBook'), saveAddrCb),
      quoteBox, dutyBox), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.cancel')),
      el('button', {onclick: async () => {
        const address = addrValue(inp);
        if (!address.name || !address.phone || !address.country
            || !address.city || !address.line1) {
          toast(t('addr.requiredShipping'), 'error');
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
          toast(t('checkout.created', {orderNo: d.order_no,
            amount: money(d.total_cents, cpState.currency)}), 'success');
          window.open(d.checkout_url, '_blank', 'noopener');
          location.hash = '#/orders';
        } catch (e) { toast(e.message, 'error'); }
      }}, t('checkout.submit')),
    ]);
  }

  /* ---------- 我的订单 ---------- */
  async function renderOrders() {
    const c = $('ordersContent');
    if (!c) return;
    c.innerHTML = '';
    const orderStatusSel = el('select', {},
      el('option', {value: ''}, t('orders.allStatus')),
      ...ORDER_STATUSES.map(s => el('option', {value: s}, statusText(s))));
    const shipmentStatusSel = el('select', {},
      el('option', {value: ''}, t('orders.allShipment')),
      ...SHIPMENT_STATUSES.map(s => el('option', {value: s}, statusText(s))));
    c.appendChild(el('div', {class: 'toolbar'},
      el('h3', {}, '📦 ' + t('orders.title')),
      el('span', {class: 'spacer'}),
      orderStatusSel, shipmentStatusSel,
      el('button', {class: 'mini ghost', onclick: addrBookDlg},
        '📇 ' + t('addr.book')),
      el('a', {class: 'mini ghost', href: '#/shop',
        style: 'text-decoration:none'}, t('orders.backToShop')),
      el('button', {class: 'mini ghost', onclick: renderOrders},
        '↻ ' + t('common.refresh'))));
    const holder = el('div', {});
    c.appendChild(holder);
    holder.appendChild(dataTable({columns: [], rows: null}));
    const buildTable = rows => dataTable({
      empty: orderStatusSel.value || shipmentStatusSel.value
        ? t('orders.emptyFiltered') : t('orders.empty'),
      columns: [
        {key: 'order_no', label: t('orders.no'), render: o =>
          el('code', {title: o.order_no}, o.order_no)},
        {key: 'items', label: t('orders.items'), sortable: false, render: o =>
          (o.items || []).map(i => `${i.product_name} ×${i.qty}`).join(' · ') || '—'},
        {key: 'total_cents', label: t('orders.amount'), render: o =>
          money(o.total_cents, o.currency)},
        {key: 'status', label: t('orders.status'), render: o => el('span', {},
          badge(o.status),
          o.shipment_status
            ? el('span', {class: 'dim', style: 'margin-left:4px'},
                t('orders.shipping') + ' ', badge(o.shipment_status))
            : null,
          o.refund_request ? el('span', {class: 'badge failed',
            style: 'margin-left:4px'},
            REFUND_LABEL[o.refund_request]
              ? t(REFUND_LABEL[o.refund_request]) : o.refund_request)
            : null)},
        {key: 'created_at', label: t('orders.placedAt'),
         render: o => when(o.created_at)},
        {key: '_act', label: t('orders.actions'), sortable: false, render: o =>
          el('span', {class: 'toolbar'},
            o.status === 'pending_payment'
              ? el('button', {class: 'mini', onclick: () => resumePay(o)},
                  t('orders.pay')) : null,
            o.status === 'pending_payment'
              ? el('button', {class: 'mini ghost', onclick: () => cancelOrder(o)},
                  t('orders.cancel')) : null,
            o.status === 'shipped'
              ? el('button', {class: 'mini', onclick: () => confirmReceipt(o)},
                  t('orders.confirmReceipt')) : null,
            canRefund(o)
              ? el('button', {class: 'mini danger', onclick: () => requestRefund(o)},
                  t('orders.requestRefund')) : null,
            o.refund_request === 'pending'
              ? el('button', {class: 'mini ghost', onclick: () => cancelRefund(o)},
                  t('orders.withdrawRefund')) : null,
            el('button', {class: 'mini ghost', onclick: () => orderDetail(o.id)},
              t('orders.detail')))},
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

  /** 已付款、已发货、已妥投均可申请退款；已有待审批申请时不再重复入口。 */
  const canRefund = o =>
    ['paid', 'shipped', 'delivered'].includes(o.status) &&
    o.refund_request !== 'pending';

  /* ---------- 继续支付 / 取消订单 ---------- */
  async function resumePay(o) {
    try {
      const d = await api(`/shop/orders/${o.id}/pay`, {method: 'POST'});
      if (d.paid) { toast(t('orders.alreadyPaid'), 'success'); renderOrders(); return; }
      if (!d.checkout_url) { toast(t('orders.checkoutFailed'), 'error'); return; }
      window.open(d.checkout_url, '_blank', 'noopener');
    } catch (e) { toast(e.message, 'error'); }
  }

  async function cancelOrder(o) {
    if (!await confirmDlg(t('orders.cancelConfirm', {orderNo: o.order_no}))) return;
    try {
      await api(`/shop/orders/${o.id}/cancel`, {method: 'POST'});
      toast(t('orders.cancelled'), 'success');
      renderOrders();
    } catch (e) { toast(e.message, 'error'); }
  }

  /* ---------- 确认收货 / 申请退款 ---------- */
  async function confirmReceipt(o) {
    if (!await confirmDlg(t('orders.receiptConfirm', {orderNo: o.order_no}))) return;
    try {
      await api(`/shop/orders/${o.id}/confirm-receipt`, {method: 'POST'});
      toast(t('orders.receiptDone'), 'success');
      renderOrders();
    } catch (e) { toast(e.message, 'error'); }
  }

  async function cancelRefund(o) {
    if (!await confirmDlg(t('refund.withdrawConfirm', {orderNo: o.order_no}))) return;
    try {
      await api(`/shop/orders/${o.id}/refund-request/cancel`, {method: 'POST'});
      toast(t('refund.withdrawnToast'), 'success');
      renderOrders();
    } catch (e) { toast(e.message, 'error'); }
  }

  /** 退款申请弹窗：可选全额或部分金额，金额以当前订单币种输入。 */
  function requestRefund(o) {
    const full = o.total_cents;
    const cur = o.currency;
    const modeFull = el('input', {type: 'radio', name: 'refundMode',
      checked: true});
    const modePartial = el('input', {type: 'radio', name: 'refundMode'});
    const amount = el('input', {type: 'number', min: '0.01',
      max: (full / 100).toFixed(2), step: '0.01',
      value: (full / 100).toFixed(2), disabled: true, style: 'width:130px'});
    modeFull.addEventListener('change', () => { amount.disabled = true; });
    modePartial.addEventListener('change', () => {
      amount.disabled = false; amount.focus();
    });
    const reason = el('input', {type: 'text',
      placeholder: t('refund.reasonPlaceholder')});
    const row = (radio, label) =>
      el('label', {style: 'display:flex;align-items:center;gap:6px'},
        radio, el('span', {}, label));

    openModal(t('refund.title', {orderNo: o.order_no, amount: money(full, cur)}),
      el('div', {class: 'form'},
        el('p', {class: 'dim'}, t('refund.note')),
        field(t('refund.amountLabel'), el('div', {
          style: 'display:flex;flex-direction:column;gap:6px'},
          row(modeFull, t('refund.amountFull', {amount: money(full, cur)})),
          el('div', {style: 'display:flex;align-items:center;gap:8px'},
            row(modePartial, t('refund.amountPartial')), amount)),
          t('refund.amountHint')),
        field(t('refund.reason'), reason)), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.cancel')),
      el('button', {onclick: async () => {
        let cents = null;
        if (modePartial.checked) {
          cents = Math.round(parseFloat(amount.value || '0') * 100);
          if (!(cents > 0 && cents <= full)) {
            toast(t('refund.amountInvalid'), 'error'); return;
          }
        }
        try {
          await api(`/shop/orders/${o.id}/refund-request`, {method: 'POST',
            body: JSON.stringify({reason: reason.value.trim(),
                                  amount_cents: cents})});
          closeModal();
          toast(t('refund.submitted'), 'success');
          renderOrders();
        } catch (e) { toast(e.message, 'error'); }
      }}, t('common.submit')),
    ]);
  }

  /* ---------- 订单详情 + 物流轨迹 ---------- */
  async function orderDetail(id) {
    let o;
    try { o = await api(`/shop/orders/${id}`); }
    catch (e) { toast(e.message, 'error'); return; }
    const addr = o.address || {};
    const collected = o.tax_collected_cents || 0;
    const amountLine = `${money(o.subtotal_cents, o.currency)} + ` +
      `${t('detail.shippingFee')} ${money(o.shipping_fee_cents, o.currency)}` +
      (o.discount_cents
        ? ` − ${t('detail.discount')} ${money(o.discount_cents, o.currency)}` +
          ` (${o.coupon_code || ''})`
        : '') +
      // 只列已代收的税费；DDU 与含税报价不在应付里，另行提示
      (collected
        ? ` + ${t('detail.tax')} ${money(collected, o.currency)}`
        : '') + ' = ';
    const body = el('div', {},
      el('p', {}, el('b', {}, t('detail.status') + ' '), badge(o.status),
        o.paid_at ? el('span', {class: 'dim'},
          ' ' + t('detail.paidAt', {time: when(o.paid_at)})) : ''),
      el('p', {}, el('b', {}, t('detail.amount') + ' '), amountLine,
        el('b', {}, money(o.total_cents, o.currency))),
      el('p', {}, el('b', {}, t('detail.shipTo') + ' '),
        `${addr.name || ''} ${addr.phone || ''} · ${addr.line1 || ''} ${addr.line2 || ''}, ` +
        `${addr.city || ''} ${addr.state || ''} ${addr.zip || ''}, ` +
        I18n.country(addr.country)),
      el('h4', {style: 'margin:12px 0 6px'}, t('detail.items')),
      el('ul', {}, ...(o.items || []).map(i =>
        el('li', {}, `${i.product_name} ×${i.qty} — ` +
          money(i.unit_price_cents * i.qty, o.currency)))));
    // 关税归属提示：DDU 订单收货时还要付钱，必须写清楚
    const dueOnDelivery = (o.incoterm === 'DDU')
      ? (o.tax_cents || 0) + (o.duty_cents || 0) : 0;
    if (dueOnDelivery) {
      body.appendChild(el('p', {class: 'dim'},
        t('detail.dutyNote', {amount: money(dueOnDelivery, o.currency)})));
    } else if (collected) {
      body.appendChild(el('p', {class: 'dim'}, t('detail.taxNote')));
    }
    if (o.shipment) {
      const s = o.shipment;
      body.appendChild(el('h4', {style: 'margin:12px 0 6px'},
        t('detail.tracking', {carrier: s.carrier || '—',
                              trackingNo: s.tracking_no || '—'}) + ' ',
        badge(s.status)));
      body.appendChild(el('div', {style: 'margin-top:8px'},
        ...(s.events || []).map(ev => el('div', {class: 'dim',
          style: 'padding:3px 0;border-bottom:1px solid rgba(255,255,255,.05)'},
          `${when(ev.occurred_at)} · ${ev.location || ''} · ${ev.description}`))));
      if (!s.events?.length) {
        body.appendChild(el('p', {class: 'dim'}, t('detail.noEvents')));
      }
    } else if (o.status === 'paid') {
      body.appendChild(el('p', {class: 'dim'}, t('detail.notShipped')));
    }
    const actions = [el('button', {class: 'ghost', onclick: closeModal},
      t('common.close'))];
    if (o.status === 'shipped') {
      actions.unshift(el('button', {onclick: async () => {
        try {
          await api(`/shop/orders/${o.id}/confirm-receipt`, {method: 'POST'});
          toast(t('orders.receiptDone'), 'success');
          closeModal(); renderOrders();
        } catch (e) { toast(e.message, 'error'); }
      }}, t('orders.confirmReceipt')));
    }
    if (canRefund(o)) {
      actions.unshift(el('button', {class: 'danger', onclick: () => {
        closeModal(); requestRefund(o);
      }}, t('orders.requestRefund')));
    }
    if (o.refund_request === 'pending') {
      actions.unshift(el('button', {class: 'ghost', onclick: () => {
        closeModal(); cancelRefund(o);
      }}, t('orders.withdrawRefund')));
    }
    openModal(t('detail.title', {orderNo: o.order_no}), body, actions);
  }

  return {show};
})();
