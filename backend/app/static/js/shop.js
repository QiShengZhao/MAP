/* === 跨境商城（买家侧）：商品浏览 / 结算下单 / 我的订单与物流轨迹 ===
   路由：#/shop（商城）与 #/orders（我的订单）；API 走 /v1/shop/*
   文案全部走 I18n；金额 / 日期 / 国家名交给 Intl 按当前语种渲染。 */
const Shop = (() => {

  const money = (cents, cur = 'USD') => I18n.money(cents, cur);
  const when = iso => I18n.dateTime(iso);
  const ORDER_STATUSES = ['pending_payment', 'paid', 'partially_shipped',
                          'shipped', 'delivered', 'cancelled',
                          'partially_refunded', 'refunded'];
  const SHIPMENT_STATUSES = ['shipped', 'in_transit', 'out_for_delivery',
                             'delivered', 'exception', 'returned'];
  const REFUND_LABEL = {pending: 'refund.pending', approved: 'refund.approved',
                        rejected: 'refund.rejected',
                        withdrawn: 'refund.withdrawn'};
  const statusText = s => t(`status.${s}`) === `status.${s}` ? s : t(`status.${s}`);
  const badge = s => el('span', {class: `badge ${s}`}, statusText(s));

  /* ---------- 转化漏斗埋点（#11）----------
     写入 /v1/shop/track → shop_funnel_events；与物流 tracking_events 无关。
     失败静默：埋点绝不能阻断下单主路径。 */
  const FUNNEL_SID_KEY = 'sf_funnel_sid';
  function funnelSessionId() {
    let sid = localStorage.getItem(FUNNEL_SID_KEY);
    if (!sid) {
      sid = (crypto.randomUUID && crypto.randomUUID()) ||
            (`s${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`);
      localStorage.setItem(FUNNEL_SID_KEY, sid);
    }
    return sid;
  }
  function trackFunnel(event, extra = {}) {
    const body = JSON.stringify({
      event,
      session_id: funnelSessionId(),
      product_id: extra.product_id || '',
      order_id: extra.order_id || '',
      path: location.pathname + (location.hash || ''),
      meta: extra.meta || {},
    });
    try {
      fetch('/v1/shop/track', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body,
        keepalive: true,
        credentials: 'same-origin',
      }).catch(() => {});
    } catch (_) {}
    if (typeof gtag === 'function') {
      try { gtag('event', event, extra.meta || {}); } catch (_) {}
    }
  }

  /* 配送分区仅管理端低频变更：会话内缓存，避免每次打开表单重复请求 */
  let zonesPromise = null;
  const fetchZones = () => zonesPromise ||
    (zonesPromise = api('/shop/zones')
      .catch(e => { zonesPromise = null; throw e; }));

  /* ---------- 购物车（localStorage 持久化） ---------- */
  const SHOP_PARAM = new URLSearchParams(location.search).get('shop') || '';
  const shopQ = () => SHOP_PARAM ? '&shop=' + encodeURIComponent(SHOP_PARAM) : '';
  const CART_KEY = 'shop_cart';
  const loadCart = () => {
    try { return JSON.parse(localStorage.getItem(CART_KEY)) || []; }
    catch (_) { return []; }
  };
  const saveCart = c => localStorage.setItem(CART_KEY, JSON.stringify(c));
  const cartCount = () => loadCart().reduce((s, i) => s + i.qty, 0);
  const isShopfront = () =>
    document.documentElement?.dataset?.app === 'shopfront';

  const isLoggedIn = () => Boolean(
    typeof S !== 'undefined' && S && S.token);

  /* ---------- 商品规格（SKU） ---------- */
  const hasVariants = p => Boolean((p.variants || []).length);

  /** 规格下拉；无规格商品返回 null。选中项通过 state.value 读取。 */
  function variantSelect(p, state, onPick) {
    if (!hasVariants(p)) return null;
    const sel = el('select', {},
      el('option', {value: ''}, t('variant.choose')),
      ...p.variants.map(v => el('option',
        {value: v.id, disabled: !v.in_stock},
        `${v.label || v.sku} — ${money(v.price_cents, p.currency)}` +
        (v.in_stock ? '' : ` (${t('variant.soldOut')})`))));
    // 只有一个在售规格时直接选中，省一次点击
    const inStock = p.variants.filter(v => v.in_stock);
    if (inStock.length === 1) sel.value = inStock[0].id;
    const sync = () => {
      state.value = p.variants.find(v => v.id === sel.value) || null;
      if (onPick) onPick();
    };
    sel.addEventListener('change', sync);
    sync();
    return field(t('variant.pick') + ' *', sel);
  }

  /** 下单/加购前解析出实际使用的规格；未选规格时返回 undefined 表示中断。 */
  function resolveVariant(p, state) {
    if (!hasVariants(p)) return null;
    if (!state.value) { toast(t('variant.required'), 'error'); return undefined; }
    return state.value;
  }

  function addToCart(p, variant = null) {
    // 有规格但未指定时，先让买家选
    if (hasVariants(p) && !variant) { variantDlg(p, 'cart'); return; }
    const cart = loadCart();
    const vid = variant ? variant.id : '';
    const unit = variant ? variant.price_cents : p.price_cents;
    const cap = Math.min(99, (variant ? variant.stock : p.stock) || 99);
    const hit = cart.find(i => i.product_id === p.id &&
                               (i.variant_id || '') === vid);
    if (hit) {
      if (hit.qty >= cap) { toast(t('cart.maxReached'), 'error'); return; }
      hit.qty += 1;
    } else {
      const available = variant ? variant.in_stock : p.in_stock;
      if (!available) { toast(t('cart.outOfStock'), 'error'); return; }
      cart.push({product_id: p.id, name: p.name,
        variant_id: vid, variant_label: variant ? variant.label : '',
        price_cents: unit, currency: p.currency, qty: 1, max: cap});
    }
    saveCart(cart);
    toast(t('cart.added', {name: cartItemName({name: p.name,
      variant_label: variant ? variant.label : ''})}), 'success');
    updateCartBtn();
    trackFunnel('add_to_cart', {product_id: p.id,
      meta: {variant_id: vid || null}});
  }

  const cartItemName = i =>
    i.variant_label ? `${i.name} — ${i.variant_label}` : i.name;

  /** 规格选择弹窗：从商品卡片进入购买或加购时使用。 */
  function variantDlg(p, mode) {
    const state = {value: null};
    const priceBox = el('p', {class: 'dim'}, '');
    const sync = () => {
      const v = state.value;
      priceBox.textContent = v
        ? `${money(v.price_cents, p.currency)} · ${v.sku}` +
          (v.stock <= 5 ? ` · ${t('catalog.lowStock', {n: v.stock})}` : '')
        : '';
    };
    openModal(`${p.name} — ${t('variant.pick')}`, el('div', {class: 'form'},
      variantSelect(p, state, sync), priceBox), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.cancel')),
      el('button', {onclick: () => {
        const v = resolveVariant(p, state);
        if (v === undefined) return;
        closeModal();
        if (mode === 'cart') addToCart(p, v);
        else checkout(p, v);
      }}, mode === 'cart' ? t('catalog.addToCart') : t('catalog.buy')),
    ]);
  }

  function updateCartBtn() {
    const b = $('shopCartBtn');
    if (!b) return;
    const label = t('cart.button', {n: cartCount()});
    b.textContent = isShopfront() ? label : `🛒 ${label}`;
  }

  function show(view) {
    if (view === 'orders') { renderOrders(); }
    else { renderCatalog(); renderHome(); }
  }

  /* ---------- 商城首页：商品卡片 ---------- */
  let curCategory = '';            // 当前分类筛选（slug），空串为全部

  /** 价格展示：多档规格显示"XX 起"。 */
  const priceLabel = p => p.price_from
    ? t('catalog.priceFrom', {amount: money(p.price_cents, p.currency)})
    : money(p.price_cents, p.currency);

  /** 星级：实心到最近整数，附条数。无评价返回 null 以免占位。 */
  function ratingBadge(p) {
    const r = p.rating || {};
    if (!r.count) return null;
    const full = Math.round(r.average);
    return el('span', {class: 'dim', style: 'font-size:12px',
      title: t('review.count', {n: r.count})},
      '★'.repeat(full) + '☆'.repeat(Math.max(0, 5 - full)) +
      ` ${r.average} (${r.count})`);
  }

  async function renderCatalog() {
    const c = $('shopContent');
    if (!c) return;
    c.innerHTML = '';
    const front = isShopfront();
    const searchInp = el('input', {type: 'search',
      placeholder: t('catalog.search'), style: 'max-width:260px'});
    if (front) {
      c.appendChild(el('div', {class: 'sf-catalog-bar'},
        searchInp,
        el('span', {class: 'spacer', style: 'flex:1'}),
        el('button', {class: 'mini ghost', id: 'shopCartBtn',
          onclick: cartDlg}, t('cart.button', {n: cartCount()})),
        el('button', {class: 'mini ghost', onclick: renderCatalog},
          t('common.refresh'))));
    } else {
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
    }
    // 分类导航：只有配置了分类才渲染，避免空栏占位
    const catBar = el('div', {class: 'toolbar',
      style: 'gap:6px;flex-wrap:wrap;margin:6px 0'});
    c.appendChild(catBar);
    api('/shop/categories' + shopQ()).then(d => {
      const cats = d.categories || [];
      if (!cats.length) return;
      const catLabel = cc => {
        const k = 'cat.' + cc.slug;
        const v = t(k);
        return v === k ? cc.name : v;   // 无翻译键时回退 DB 原名
      };
      const chip = (slug, label) => el('button', {
        class: 'mini' + (curCategory === slug ? '' : ' ghost'),
        onclick: () => { curCategory = slug; renderCatalog(); }}, label);
      catBar.appendChild(chip('', t('catalog.allCategories')));
      for (const cc of cats) {
        catBar.appendChild(chip(cc.slug,
          `${catLabel(cc)}${cc.product_count ? ` (${cc.product_count})` : ''}`));
        for (const kid of (cc.children || [])) {
          catBar.appendChild(chip(kid.slug, `· ${catLabel(kid)}`));
        }
      }
    }).catch(() => {});

    const grid = el('div', {class: front ? 'sf-product-grid' : 'billing-grid'});
    c.appendChild(grid);
    grid.appendChild(el('div', {class: 'skeleton'}));
    const productCard = (p) => productCardImpl(p, front);
    function productCardImpl(p, front) {
      if (!front) {
        return el('div', {class: 'card'},
          p.image_url ? el('img', {src: p.image_url, alt: p.name,
            loading: 'lazy', decoding: 'async',
            style: 'width:100%;height:140px;object-fit:cover;border-radius:10px;margin-bottom:8px'})
            : null,
          el('h3', {}, p.name),
          ratingBadge(p),
          p.description ? el('p', {class: 'dim'}, p.description) : null,
          el('div', {style: 'display:flex;align-items:center;gap:10px;margin-top:10px;flex-wrap:wrap'},
            el('b', {style: 'font-size:18px'}, priceLabel(p)),
            p.in_stock && p.stock <= 5
              ? el('span', {class: 'badge pending_payment'},
                  t('catalog.lowStock', {n: p.stock}))
              : null,
            el('span', {class: 'spacer'}),
            el('button', {class: 'mini ghost',
              onclick: () => openProduct(p.id)}, t('catalog.details')),
            p.in_stock
              ? el('span', {style: 'display:flex;gap:6px'},
                  el('button', {class: 'mini', onclick: () => buyNow(p)},
                    t('catalog.buy')),
                  el('button', {class: 'mini ghost',
                    onclick: () => addToCart(p)}, t('catalog.addToCart')))
              : el('span', {class: 'badge failed'}, t('catalog.outOfStock'))));
      }
      const media = el('div', {class: 'sf-product-media'});
      if (p.image_url) {
        media.appendChild(el('img', {src: p.image_url, alt: p.name,
          loading: 'lazy', decoding: 'async'}));
      }
      return el('article', {class: 'sf-product'},
        media,
        el('div', {class: 'sf-product-body'},
          el('h3', {}, p.name),
          ratingBadge(p),
          p.description ? el('p', {}, p.description) : null,
          el('div', {class: 'sf-product-foot'},
            el('span', {class: 'price'}, priceLabel(p)),
            p.in_stock && p.stock <= 5
              ? el('span', {class: 'badge pending_payment'},
                  t('catalog.lowStock', {n: p.stock}))
              : null,
            el('span', {class: 'spacer'}),
            el('button', {class: 'mini ghost',
              onclick: () => openProduct(p.id)}, t('catalog.details')),
            p.in_stock
              ? el('span', {style: 'display:flex;gap:6px;flex-wrap:wrap'},
                  el('button', {class: 'mini', onclick: () => buyNow(p)},
                    t('catalog.buy')),
                  el('button', {class: 'mini ghost',
                    onclick: () => addToCart(p)}, t('catalog.addToCart')))
              : el('span', {class: 'badge failed'}, t('catalog.outOfStock')))));
    }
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
      const langQ = `lang=${I18n.locale()}`;
      const d = await api('/shop/products' +
        (curCategory ? `?category=${encodeURIComponent(curCategory)}&${langQ}`
                     : `?${langQ}`) + shopQ());
      const all = d.products || [];
      const productImages = all.filter(p => p.image_url);
      document.querySelectorAll('[data-product-image]').forEach((node, i) => {
        const product = productImages[i % Math.max(productImages.length, 1)];
        if (!product) {
          node.style.display = 'none';
          return;
        }
        node.src = product.image_url;
        node.alt = product.name || '';
      });
      document.querySelectorAll('.sf-product-visual').forEach((node, i) => {
        const product = productImages[i % Math.max(productImages.length, 1)];
        if (product) node.style.backgroundImage = `url("${product.image_url}")`;
      });
      searchInp.addEventListener('input', () => {
        const kw = searchInp.value.trim().toLowerCase();
        fillGrid(!kw ? all : all.filter(p =>
          (p.name || '').toLowerCase().includes(kw) ||
          (p.description || '').toLowerCase().includes(kw)));
      });
      fillGrid(all);
    } catch (e) { grid.innerHTML = ''; toast(e.message, 'error'); }
  }

  /* ---------- 首页扩展模块：分类展示 / 促销活动 / 热门商品 ---------- */
  let _homeCats = null, _homeProducts = null, _countTimers = [];

  function catLabel(cc) {
    const k = 'cat.' + cc.slug;
    const v = t(k);
    return v === k ? cc.name : v;   // 无翻译键时回退 DB 原名
  }

  async function renderHome() {
    if (!$('catShowcase') && !$('promos') && !$('trending')) return;
    if (_homeCats === null) {
      try { const d = await api('/shop/categories' + shopQ()); _homeCats = d.categories || []; }
      catch (e) { _homeCats = []; }
    }
    if (_homeProducts === null) {
      try { const d = await api('/shop/products?lang=' + I18n.locale() + shopQ()); _homeProducts = d.products || []; }
      catch (e) { _homeProducts = []; }
    }
    renderCatShowcase(_homeCats);
    renderPromos();
    renderTrending(_homeProducts);
  }

  function renderCatShowcase(cats) {
    const box = $('catShowcase'); if (!box) return;
    box.innerHTML = '';
    if (!cats.length) { box.innerHTML = '<p class="sf-empty-hint">' + t('home.emptyHint') + '</p>'; return; }
    const palette = ['#E63A27', '#19142D', '#2e6078', '#d9892b', '#2f9e5f', '#7b4dff', '#0f8a8a', '#c92f1f'];
    cats.forEach((c, i) => {
      box.appendChild(el('button', {class: 'sf-cat-card', type: 'button',
        onclick: () => {
          curCategory = c.slug; renderCatalog();
          document.getElementById('products')?.scrollIntoView({behavior: 'smooth'});
        }},
        el('span', {class: 'sf-cat-ico', style: `background:${palette[i % palette.length]}`},
          (c.icon || c.name || '?').slice(0, 1).toUpperCase()),
        el('span', {class: 'sf-cat-name'}, catLabel(c)),
        c.product_count ? el('span', {class: 'sf-cat-count'}, String(c.product_count)) : null));
    });
  }

  function startPromoCountdowns() {
    _countTimers.forEach(clearInterval); _countTimers = [];
    document.querySelectorAll('[data-countdown]').forEach(node => {
      const end = Date.now() + (2 * 3600 + 13 * 60) * 1000;   // 演示：2 小时 13 分倒计时
      const pad = n => String(n).padStart(2, '0');
      const tick = () => {
        const s = Math.max(0, Math.floor((end - Date.now()) / 1000));
        node.textContent = `${pad(Math.floor(s / 3600))}:${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
      };
      tick(); _countTimers.push(setInterval(tick, 1000));
    });
  }

  function renderPromos() {
    const box = $('promos'); if (!box) return;
    box.innerHTML = '';
    const cards = [
      {cls: 'flash',  title: t('home.flashTitle'),  body: t('home.flashBody'),  countdown: true},
      {cls: 'new',    title: t('home.newTitle'),    body: t('home.newBody')},
      {cls: 'brand',  title: t('home.brandTitle'),  body: t('home.brandBody')},
    ];
    cards.forEach(c => {
      const children = [
        el('span', {class: 'sf-promo-tag'}, t('home.endsIn')),
        el('h3', {}, c.title),
        el('p', {}, c.body),
      ];
      if (c.countdown) children.push(el('div', {class: 'sf-promo-count', 'data-countdown': ''}, '00:00:00'));
      children.push(el('a', {class: 'sf-promo-cta', href: '#products'}, t('home.viewAll') + ' →'));
      box.appendChild(el('article', {class: 'sf-promo ' + c.cls}, ...children));
    });
    startPromoCountdowns();
  }

  function renderTrending(products) {
    const box = $('trending'); if (!box) return;
    box.innerHTML = '';
    const list = [...products]
      .sort((a, b) => ((b.rating && b.rating.average) || 0) - ((a.rating && a.rating.average) || 0))
      .slice(0, 8);
    if (!list.length) { box.innerHTML = '<p class="sf-empty-hint">' + t('home.emptyHint') + '</p>'; return; }
    for (const p of list) box.appendChild(productCard(p));
  }

  /* ---------- 访客结算 ---------- */
  /** 未登录时在结算表单插入邮箱字段；已登录返回空节点与空值。
   *  value() 返回 undefined 表示校验未过、应中断提交。 */
  function guestEmailInput() {
    if (isLoggedIn()) return {node: null, value: () => ''};
    const inp = el('input', {type: 'email', placeholder: 'you@example.com',
      autocomplete: 'email'});
    return {
      node: field(t('guest.email') + ' *', inp, t('guest.emailHint')),
      value() {
        const v = inp.value.trim().toLowerCase();
        if (!v.includes('@') || v.length < 5) {
          toast(t('guest.emailRequired'), 'error');
          return undefined;
        }
        return v;
      },
    };
  }

  /** 下单成功后的处理：访客展示一次性查询令牌，会员直接跳订单页。 */
  function afterOrderPlaced(d, currency) {
    toast(t('checkout.created', {orderNo: d.order_no,
      amount: money(d.total_cents, currency)}), 'success');
    if (d.checkout_url) {
      trackFunnel('payment_redirect', {order_id: d.order_id || '',
        meta: {order_no: d.order_no || ''}});
      window.open(d.checkout_url, '_blank', 'noopener');
    }
    if (!d.guest_token) { location.hash = '#/orders'; return; }
    guestTokenDlg(d.order_no, d.guest_token);
  }

  /** 令牌只返回一次，必须让买家显式保存，否则再也查不到订单。 */
  function guestTokenDlg(orderNo, token) {
    const box = el('textarea', {readonly: true, rows: 3,
      style: 'width:100%;font-family:monospace;font-size:12px'});
    box.value = `${t('guest.orderNo')}: ${orderNo}\n${t('guest.token')}: ${token}`;
    openModal(t('guest.saveLink'), el('div', {class: 'form'},
      el('p', {class: 'dim'}, t('guest.tokenNote')),
      box), [
      el('button', {class: 'ghost', onclick: () => {
        box.select();
        try {
          navigator.clipboard.writeText(box.value);
          toast(t('guest.copied'), 'success');
        } catch (_) { document.execCommand('copy'); }
      }}, t('guest.copyLink')),
      el('button', {onclick: () => {
        closeModal();
        guestLookupDlg(orderNo, token);
      }}, t('common.confirm')),
    ]);
  }

  /** 访客查单：订单号 + 令牌；已登录时额外提供认领入口。 */
  function guestLookupDlg(orderNo = '', token = '') {
    const noInp = el('input', {type: 'text', value: orderNo,
      placeholder: 'SHOP-...'});
    const tkInp = el('input', {type: 'text', value: token});
    const result = el('div', {});

    async function lookup() {
      const payload = {order_no: noInp.value.trim(),
                       token: tkInp.value.trim()};
      if (!payload.order_no || !payload.token) return;
      try {
        const o = await api('/shop/guest/orders/lookup',
          {method: 'POST', body: JSON.stringify(payload)});
        result.innerHTML = '';
        result.appendChild(orderSummaryNode(o));
        if (isLoggedIn()) {
          result.appendChild(el('div', {class: 'toolbar',
            style: 'margin-top:10px'},
            el('button', {class: 'mini', onclick: async () => {
              try {
                await api('/shop/orders/claim', {method: 'POST',
                  body: JSON.stringify(payload)});
                toast(t('guest.claimed'), 'success');
                closeModal(); renderOrders();
              } catch (e) { toast(e.message, 'error'); }
            }}, t('guest.claim'))));
        } else {
          result.appendChild(el('p', {class: 'dim'},
            t('guest.signInToClaim')));
        }
      } catch (e) {
        result.innerHTML = '';
        result.appendChild(el('p', {class: 'dim'}, e.message));
      }
    }

    openModal(t('guest.lookup'), el('div', {class: 'form'},
      el('p', {class: 'dim'}, t('guest.lookupHint')),
      field(t('guest.orderNo'), noInp),
      field(t('guest.token'), tkInp),
      result), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.close')),
      el('button', {onclick: lookup}, t('guest.lookupSubmit')),
    ]);
    if (orderNo && token) lookup();
  }

  /** 订单摘要节点（访客查单与详情弹窗共用的金额/物流片段）。 */
  function orderSummaryNode(o) {
    const box = el('div', {});
    box.appendChild(el('p', {}, el('b', {}, t('detail.status') + ' '),
      badge(o.status)));
    box.appendChild(el('p', {}, el('b', {}, t('detail.amount') + ' '),
      money(o.total_cents, o.currency)));
    box.appendChild(el('ul', {}, ...(o.items || []).map(i =>
      el('li', {}, `${i.product_name}` +
        (i.variant_label ? ` — ${i.variant_label}` : '') +
        ` ×${i.qty} — ` + money(i.unit_price_cents * i.qty, o.currency)))));
    // 一单可能多个包裹（B2）。逐条列出，别只显示其中一个——买家看到的运单号
    // 若随刷新变来变去，会以为系统在乱改他的订单。
    for (const s of (o.shipments || (o.shipment ? [o.shipment] : []))) {
      box.appendChild(el('p', {class: 'dim'},
        t('detail.tracking', {carrier: s.carrier || '—',
                              trackingNo: s.tracking_no || '—'})));
    }
    return box;
  }

  /** 立即购买：有规格先选规格，无规格直接进结算。 */
  function buyNow(p) {
    if (hasVariants(p)) { variantDlg(p, 'buy'); return; }
    checkout(p, null);
  }

  /* ---------- 商品详情弹窗（规格 + 评价） ---------- */
  async function productDetailDlg(productId) {
    let p, rv = {summary: {}, reviews: []};
    try {
      [p, rv] = await Promise.all([
        api(`/shop/products/${productId}?lang=${I18n.locale()}`),
        api(`/shop/products/${productId}/reviews`).catch(
          () => ({summary: {average: 0, count: 0}, reviews: []})),
      ]);
    } catch (e) { toast(e.message, 'error'); return; }
    trackFunnel('product_view', {product_id: p.id || productId});

    const body = el('div', {});
    if (p.image_url) {
      body.appendChild(el('img', {src: p.image_url, alt: p.name,
        loading: 'lazy',
        style: 'width:100%;max-height:240px;object-fit:cover;border-radius:10px'}));
    }
    body.appendChild(el('p', {},
      el('b', {style: 'font-size:18px'}, priceLabel(p)),
      p.in_stock ? null : el('span', {class: 'badge failed',
        style: 'margin-left:8px'}, t('catalog.outOfStock'))));
    if (p.description) body.appendChild(el('p', {class: 'dim'}, p.description));

    if (hasVariants(p)) {
      body.appendChild(el('h4', {style: 'margin:12px 0 6px'},
        t('variant.pick')));
      body.appendChild(el('div', {style: 'display:flex;flex-wrap:wrap;gap:6px'},
        ...p.variants.map(v => el('span',
          {class: 'badge ' + (v.in_stock ? 'paid' : 'failed')},
          `${v.label || v.sku} · ${money(v.price_cents, p.currency)}`))));
    }

    // 评价区
    const sum = rv.summary || {};
    body.appendChild(el('h4', {style: 'margin:14px 0 6px'},
      t('review.title') + (sum.count
        ? ` — ★ ${sum.average} (${t('review.count', {n: sum.count})})` : '')));
    if (!(rv.reviews || []).length) {
      body.appendChild(el('p', {class: 'dim'}, t('review.none')));
    }
    for (const r of (rv.reviews || [])) {
      body.appendChild(el('div', {
        style: 'padding:8px 0;border-bottom:1px solid rgba(128,128,128,.18)'},
        el('div', {},
          el('b', {}, '★'.repeat(r.rating) + '☆'.repeat(5 - r.rating)),
          el('span', {class: 'dim', style: 'margin-left:8px'},
            `${r.display_name} · ${when(r.created_at)}` +
            (r.variant_sku ? ` · ${r.variant_sku}` : ''))),
        r.title ? el('div', {}, el('b', {}, r.title)) : null,
        r.body ? el('p', {class: 'dim', style: 'margin:4px 0'}, r.body) : null,
        r.reply ? el('p', {class: 'dim', style: 'margin:4px 0 0 12px'},
          `${t('review.sellerReply')}: ${r.reply}`) : null));
    }

    const actions = [el('button', {class: 'ghost', onclick: closeModal},
      t('common.close'))];
    if (p.in_stock) {
      actions.unshift(el('button', {class: 'ghost', onclick: () => {
        closeModal(); addToCart(p);
      }}, t('catalog.addToCart')));
      actions.unshift(el('button', {onclick: () => {
        closeModal(); buyNow(p);
      }}, t('catalog.buy')));
    }
    // SEO 体验：详情弹窗期间页面标题显示商品名（≤60 字符），关闭后恢复默认
    const _prevTitle = document.title;
    document.title = `${(p.name || '').slice(0, 48)} | MAP Shop`;
    const _origClose = closeModal;
    closeModal = () => { _origClose(); document.title = _prevTitle; closeModal = _origClose; };
    openModal(p.name, body, actions);
  }

  function openProduct(productId) {
    const target = `#/product/${encodeURIComponent(productId)}`;
    if (location.hash === target) productDetailDlg(productId);
    else location.hash = target;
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
  function checkout(p, variant = null) {
    trackFunnel('begin_checkout', {product_id: p.id,
      meta: {variant_id: variant ? variant.id : null, source: 'buy_now'}});
    const unitPrice = variant ? variant.price_cents : p.price_cents;
    const maxQty = Math.min(99, (variant ? variant.stock : p.stock) || 99);
    const qty = el('input', {type: 'number', min: '1', max: String(maxQty),
      value: '1', style: 'width:90px'});
    const inp = {};
    const cpState = {subtotal: unitPrice, discount: 0, currency: p.currency};
    const saveAddrCb = el('input', {type: 'checkbox'});
    const guestInp = guestEmailInput();
    const quoteBox = el('p', {class: 'dim'}, t('checkout.quoteHint'));
    // 关税提示单独一行：DDU 下必须让买家知道收货还要付钱
    const dutyBox = el('p', {class: 'dim',
      style: 'font-size:12px;opacity:.85'}, '');

    async function quote() {
      const cc = (inp.country.value || '').trim();
      const n = Math.max(1, parseInt(qty.value || '1', 10));
      cpState.subtotal = unitPrice * n;
      if (cc.length !== 2) { quoteBox.textContent = t('checkout.quoteHint'); return; }
      try {
        const q = await api(`/shop/quote?product_id=${p.id}` +
          (variant ? `&variant_id=${variant.id}` : '') +
          `&country=${encodeURIComponent(cc)}&qty=${n}`);
        quoteBox.textContent = quoteText(q, cpState.discount);
        dutyBox.textContent = dutyNotice(q);
      } catch (e) {
        quoteBox.textContent = t('checkout.unavailable', {error: e.message});
      }
    }
    qty.addEventListener('change', quote);

    openModal(t('checkout.title', {
      name: p.name + (variant ? ` — ${variant.label}` : '')}),
      el('div', {class: 'form'},
      field(t('checkout.qty'), qty),
      guestInp.node,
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
        const guestEmail = guestInp.value();
        if (guestEmail === undefined) return;
        try {
          const d = await api('/shop/orders', {method: 'POST',
            body: JSON.stringify({product_id: p.id,
              variant_id: variant ? variant.id : null,
              qty: Math.max(1, parseInt(qty.value || '1', 10)), address,
              coupon_code: (cpState.inp.value || '').trim() || null,
              guest_email: guestEmail || null})});
          if (saveAddrCb.checked) {
            api('/shop/addresses', {method: 'POST',
              body: JSON.stringify(address)}).catch(() => {});
          }
          closeModal();
          afterOrderPlaced(d, p.currency);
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
        el('span', {style: 'flex:1'}, cartItemName(i)),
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
    trackFunnel('begin_checkout', {meta: {source: 'cart',
      items: cartCount()}});
    const cart = loadCart();
    if (!cart.length) { toast(t('cart.emptyShort'), 'error'); return; }
    closeModal();
    const inp = {};
    const cpState = {
      subtotal: cart.reduce((s, i) => s + i.price_cents * i.qty, 0),
      discount: 0, currency: cart[0].currency};
    const saveAddrCb = el('input', {type: 'checkbox'});
    const cartGuest = guestEmailInput();
    const quoteBox = el('p', {class: 'dim'}, t('checkout.quoteHint'));
    // 关税提示单独一行：DDU 下必须让买家知道收货还要付钱
    const dutyBox = el('p', {class: 'dim',
      style: 'font-size:12px;opacity:.85'}, '');
    // 带规格的行用 pid~variantId 语法，后端按规格分别计重计价
    const itemsParam = () => cart.map(i =>
      `${i.product_id}${i.variant_id ? '~' + i.variant_id : ''}:${i.qty}`)
      .join(',');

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
        cart.map(i => `${cartItemName(i)} ×${i.qty}`).join(' · ')),
      cartGuest.node,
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
        const guestEmail = cartGuest.value();
        if (guestEmail === undefined) return;
        try {
          const d = await api('/shop/orders', {method: 'POST',
            body: JSON.stringify({
              items: cart.map(i => ({product_id: i.product_id,
                                     variant_id: i.variant_id || null,
                                     qty: i.qty})),
              address,
              coupon_code: (cpState.inp.value || '').trim() || null,
              guest_email: guestEmail || null})});
          if (saveAddrCb.checked) {
            api('/shop/addresses', {method: 'POST',
              body: JSON.stringify(address)}).catch(() => {});
          }
          saveCart([]); updateCartBtn();
          closeModal();
          afterOrderPlaced(d, cpState.currency);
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
      el('button', {class: 'mini ghost', onclick: reviewableDlg},
        t('review.write')),
      el('button', {class: 'mini ghost', onclick: myReviewsDlg},
        t('review.myReviews')),
      el('button', {class: 'mini ghost', onclick: myReturnsDlg},
        t('rma.myReturns')),
      el('button', {class: 'mini ghost', onclick: () => guestLookupDlg()},
        t('guest.lookup')),
      // 未登录的访客走订单号+令牌，登录用户走工单列表
      el('button', {class: 'mini ghost',
        onclick: () => (isLoggedIn() ? supportDlg() : guestSupportDlg())},
        '💬 ' + t('support.title')),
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
          (o.items || []).map(i => i.product_name +
            (i.variant_label ? ` — ${i.variant_label}` : '') +
            ` ×${i.qty}`).join(' · ') || '—'},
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
            canReturn(o)
              ? el('button', {class: 'mini ghost',
                  onclick: () => orderDetail(o.id, 'return')},
                  t('rma.request')) : null,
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

  /** 已发货 / 已妥投才谈得上退货（未发货直接走退款即可）。 */
  // 部分发货/部分退款的订单手里同样有货，退货入口不能因此消失。
  const canReturn = o => ['partially_shipped', 'shipped', 'delivered',
                          'partially_refunded'].includes(o.status);

  /** 已付款、已发货、已妥投均可申请退款；已有待审批申请时不再重复入口。
   *  与后端 REFUNDABLE_STATUSES 对齐：partially_refunded 必须在内，否则买家
   *  第一次部分退款之后就再也申请不了第二次售后。 */
  const canRefund = o =>
    ['paid', 'partially_shipped', 'shipped', 'delivered',
     'partially_refunded'].includes(o.status) &&
    o.refund_request !== 'pending';

  /* ---------- 继续支付 / 取消订单 ---------- */
  async function resumePay(o) {
    try {
      const d = await api(`/shop/orders/${o.id}/pay`, {method: 'POST'});
      if (d.paid) {
        trackFunnel('payment_success', {order_id: o.id,
          meta: {order_no: o.order_no || ''}});
        toast(t('orders.alreadyPaid'), 'success'); renderOrders(); return;
      }
      if (!d.checkout_url) {
        trackFunnel('payment_fail', {order_id: o.id,
          meta: {reason: 'no_checkout_url'}});
        toast(t('orders.checkoutFailed'), 'error'); return;
      }
      trackFunnel('payment_redirect', {order_id: o.id,
        meta: {order_no: o.order_no || '', source: 'resume'}});
      window.open(d.checkout_url, '_blank', 'noopener');
    } catch (e) {
      trackFunnel('payment_fail', {order_id: o.id,
        meta: {reason: String(e.message || 'error').slice(0, 80)}});
      toast(e.message, 'error');
    }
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

  /* ---------- 商品评价（买家侧） ---------- */
  async function reviewableDlg() {
    let items = [];
    try { items = (await api('/shop/reviewable')).items || []; }
    catch (e) { toast(e.message, 'error'); return; }
    const list = el('div', {});
    if (!items.length) {
      list.appendChild(el('p', {class: 'dim'}, t('review.nothingToReview')));
    }
    for (const i of items) {
      list.appendChild(el('div', {style: 'display:flex;gap:8px;' +
        'align-items:center;padding:6px 0;' +
        'border-bottom:1px solid rgba(128,128,128,.18)'},
        el('span', {style: 'flex:1'},
          i.product_name + (i.variant_label ? ` — ${i.variant_label}` : '')),
        el('code', {class: 'dim'}, i.order_no),
        el('button', {class: 'mini', onclick: () => {
          closeModal(); writeReviewDlg(i);
        }}, t('review.write'))));
    }
    openModal(t('review.write'), el('div', {}, list), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.close')),
    ]);
  }

  function writeReviewDlg(item) {
    const rating = el('select', {}, ...[5, 4, 3, 2, 1].map(n =>
      el('option', {value: String(n)}, '★'.repeat(n) + '☆'.repeat(5 - n))));
    const title = el('input', {type: 'text', maxlength: 128});
    const bodyInp = el('textarea', {rows: 4,
      placeholder: t('review.bodyPlaceholder'), style: 'width:100%'});
    const name = el('input', {type: 'text', maxlength: 64});
    openModal(t('review.writeFor', {name: item.product_name}),
      el('div', {class: 'form'},
        field(t('review.rating'), rating),
        field(t('review.headline'), title),
        field(t('review.body'), bodyInp),
        field(t('review.displayName'), name, t('review.displayNameHint'))), [
      el('button', {class: 'ghost', onclick: () => {
        closeModal(); reviewableDlg();
      }}, t('common.back')),
      el('button', {onclick: async () => {
        try {
          await api('/shop/reviews', {method: 'POST', body: JSON.stringify({
            order_item_id: item.order_item_id,
            rating: parseInt(rating.value, 10),
            title: title.value.trim(), body: bodyInp.value.trim(),
            display_name: name.value.trim()})});
          closeModal();
          toast(t('review.submitted'), 'success');
        } catch (e) { toast(e.message, 'error'); }
      }}, t('common.submit')),
    ]);
  }

  async function myReviewsDlg() {
    let rows = [];
    try { rows = (await api('/shop/my-reviews')).reviews || []; }
    catch (e) { toast(e.message, 'error'); return; }
    const NOTE = {pending: 'review.pendingNote', rejected: 'review.rejectedNote'};
    const list = el('div', {});
    if (!rows.length) list.appendChild(el('p', {class: 'dim'}, t('review.none')));
    for (const r of rows) {
      list.appendChild(el('div', {
        style: 'padding:8px 0;border-bottom:1px solid rgba(128,128,128,.18)'},
        el('div', {},
          el('b', {}, '★'.repeat(r.rating) + '☆'.repeat(5 - r.rating)),
          NOTE[r.status]
            ? el('span', {class: 'badge failed', style: 'margin-left:8px'},
                t(NOTE[r.status]))
            : null,
          el('span', {class: 'dim', style: 'margin-left:8px'},
            when(r.created_at))),
        r.title ? el('div', {}, el('b', {}, r.title)) : null,
        r.body ? el('p', {class: 'dim', style: 'margin:4px 0'}, r.body) : null,
        r.reply ? el('p', {class: 'dim', style: 'margin:4px 0 0 12px'},
          `${t('review.sellerReply')}: ${r.reply}`) : null));
    }
    openModal(t('review.myReviews'), el('div', {}, list), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.close')),
    ]);
  }

  /* ---------- 退货（RMA） ---------- */
  const RMA_LABEL = s => t(`rma.status.${s}`) === `rma.status.${s}`
    ? s : t(`rma.status.${s}`);

  /** 发起退货：可整单退，也可勾选部分行与数量。 */
  function returnDlg(order) {
    const reason = el('input', {type: 'text',
      placeholder: t('rma.reasonPlaceholder')});
    const wholeRadio = el('input', {type: 'radio', name: 'rmaScope',
      checked: true});
    const partRadio = el('input', {type: 'radio', name: 'rmaScope'});
    const rows = (order.items || []).map(i => {
      const cb = el('input', {type: 'checkbox', disabled: true});
      const qty = el('input', {type: 'number', min: '1', max: String(i.qty),
        value: String(i.qty), disabled: true, style: 'width:70px'});
      return {item: i, cb, qty, node: el('div', {
        style: 'display:flex;gap:8px;align-items:center;padding:3px 0'},
        cb, el('span', {style: 'flex:1'},
          i.product_name + (i.variant_label ? ` — ${i.variant_label}` : '')),
        el('span', {class: 'dim'}, t('rma.qty')), qty)};
    });
    const setPart = on => rows.forEach(r => {
      r.cb.disabled = !on;
      r.qty.disabled = !on || !r.cb.checked;
    });
    rows.forEach(r => r.cb.addEventListener('change', () => {
      r.qty.disabled = !r.cb.checked;
    }));
    wholeRadio.addEventListener('change', () => setPart(false));
    partRadio.addEventListener('change', () => setPart(true));
    const scope = (radio, label) =>
      el('label', {style: 'display:flex;align-items:center;gap:6px'},
        radio, el('span', {}, label));

    openModal(t('rma.title', {orderNo: order.order_no}),
      el('div', {class: 'form'},
        field(t('rma.reason'), reason),
        field(t('rma.whichItems'), el('div', {
          style: 'display:flex;flex-direction:column;gap:6px'},
          scope(wholeRadio, t('rma.wholeOrder')),
          scope(partRadio, t('rma.pickItems')),
          ...rows.map(r => r.node)))), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.cancel')),
      el('button', {onclick: async () => {
        const body = {reason: reason.value.trim()};
        if (partRadio.checked) {
          const picked = rows.filter(r => r.cb.checked).map(r => ({
            order_item_id: r.item.order_item_id || r.item.id,
            qty: Math.max(1, parseInt(r.qty.value || '1', 10))}));
          if (!picked.length) { toast(t('variant.required'), 'error'); return; }
          body.items = picked;
        }
        try {
          await api(`/shop/orders/${order.id}/returns`,
            {method: 'POST', body: JSON.stringify(body)});
          closeModal();
          toast(t('rma.submitted'), 'success');
          renderOrders();
        } catch (e) { toast(e.message, 'error'); }
      }}, t('common.submit')),
    ]);
  }

  async function myReturnsDlg() {
    let rows = [];
    try { rows = (await api('/shop/returns')).returns || []; }
    catch (e) { toast(e.message, 'error'); return; }
    const list = el('div', {});
    if (!rows.length) list.appendChild(el('p', {class: 'dim'}, t('rma.none')));
    for (const r of rows) {
      const addr = r.return_address || {};
      const hasAddr = Boolean(addr.line1);
      list.appendChild(el('div', {
        style: 'padding:8px 0;border-bottom:1px solid rgba(128,128,128,.18)'},
        el('div', {style: 'display:flex;gap:8px;align-items:center'},
          el('code', {}, `${t('rma.rmaNo')} ${r.rma_no}`),
          el('span', {class: 'badge'}, RMA_LABEL(r.status)),
          el('span', {class: 'spacer', style: 'flex:1'}),
          el('span', {class: 'dim'},
            `${t('rma.refundAmount')} ${money(r.refund_amount_cents)}`)),
        el('p', {class: 'dim', style: 'margin:4px 0'},
          (r.items || []).map(i =>
            `${i.product_name} ×${i.qty}`).join(' · ')),
        // 批准后才有退货地址，此前明确告知买家先别寄
        hasAddr
          ? el('p', {class: 'dim', style: 'margin:4px 0'},
              `${t('rma.returnAddress')}: ${addr.name || ''} ${addr.line1 || ''}, ` +
              `${addr.city || ''} ${addr.zip || ''}, ` +
              I18n.country(addr.country || ''))
          : (r.status === 'requested'
              ? el('p', {class: 'dim'}, t('rma.awaitingAddress')) : null),
        r.tracking_no
          ? el('p', {class: 'dim'}, `${r.carrier} · ${r.tracking_no}`) : null,
        el('div', {class: 'toolbar', style: 'margin-top:6px'},
          r.status === 'approved'
            ? el('button', {class: 'mini', onclick: () => {
                closeModal(); shipReturnDlg(r);
              }}, t('rma.shipBack')) : null,
          ['requested', 'approved'].includes(r.status)
            ? el('button', {class: 'mini ghost', onclick: async () => {
                if (!await confirmDlg(
                  t('rma.cancelConfirm', {rmaNo: r.rma_no}))) return;
                try {
                  await api(`/shop/returns/${r.id}/cancel`, {method: 'POST'});
                  toast(t('rma.cancelled'), 'success');
                  closeModal(); myReturnsDlg();
                } catch (e) { toast(e.message, 'error'); }
              }}, t('rma.cancel')) : null)));
    }
    openModal(t('rma.myReturns'), el('div', {}, list), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.close')),
    ]);
  }

  function shipReturnDlg(r) {
    const carrier = el('input', {type: 'text', placeholder: 'USPS / DHL ...'});
    const trackingNo = el('input', {type: 'text'});
    openModal(t('rma.shipBack'), el('div', {class: 'form'},
      field(t('rma.carrier') + ' *', carrier),
      field(t('rma.trackingNo') + ' *', trackingNo)), [
      el('button', {class: 'ghost', onclick: () => {
        closeModal(); myReturnsDlg();
      }}, t('common.back')),
      el('button', {onclick: async () => {
        if (!carrier.value.trim() || !trackingNo.value.trim()) {
          toast(t('addr.requiredFields'), 'error'); return;
        }
        try {
          await api(`/shop/returns/${r.id}/ship`, {method: 'POST',
            body: JSON.stringify({carrier: carrier.value.trim(),
                                  tracking_no: trackingNo.value.trim()})});
          toast(t('rma.shipped'), 'success');
          closeModal(); myReturnsDlg();
        } catch (e) { toast(e.message, 'error'); }
      }}, t('common.submit')),
    ]);
  }

  /* ---------- 订单详情 + 物流轨迹 ---------- */
  async function orderDetail(id, intent = '') {
    let o;
    try { o = await api(`/shop/orders/${id}`); }
    catch (e) { toast(e.message, 'error'); return; }
    if (intent === 'return') { returnDlg(o); return; }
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
        el('li', {}, i.product_name +
          (i.variant_label ? ` — ${i.variant_label}` : '') +
          ` ×${i.qty} — ` + money(i.unit_price_cents * i.qty, o.currency)))));
    // 关税归属提示：DDU 订单收货时还要付钱，必须写清楚
    const dueOnDelivery = (o.incoterm === 'DDU')
      ? (o.tax_cents || 0) + (o.duty_cents || 0) : 0;
    if (dueOnDelivery) {
      body.appendChild(el('p', {class: 'dim'},
        t('detail.dutyNote', {amount: money(dueOnDelivery, o.currency)})));
    } else if (collected) {
      body.appendChild(el('p', {class: 'dim'}, t('detail.taxNote')));
    }
    const parcels = o.shipments || (o.shipment ? [o.shipment] : []);
    if (parcels.length) {
      for (const s of parcels) {
        body.appendChild(el('h4', {style: 'margin:12px 0 6px'},
          t('detail.tracking', {carrier: s.carrier || '—',
                                trackingNo: s.tracking_no || '—'}) + ' ',
          badge(s.status)));
        // 这个包裹里装了什么。部分发货时这是买家最想知道的一件事：哪几件
        // 已经在路上、哪几件还没出库。只有一个包裹时不必赘述。
        if (parcels.length > 1 && s.items?.length) {
          body.appendChild(el('p', {class: 'dim'},
            s.items.map(i => `${i.product_name} ×${i.qty}`).join('、')));
        }
        body.appendChild(el('div', {style: 'margin-top:8px'},
          ...(s.events || []).map(ev => el('div', {class: 'dim',
            style: 'padding:3px 0;border-bottom:1px solid rgba(255,255,255,.05)'},
            `${when(ev.occurred_at)} · ${ev.location || ''} · ${ev.description}`))));
        if (!s.events?.length) {
          body.appendChild(el('p', {class: 'dim'}, t('detail.noEvents')));
        }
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
    if (canReturn(o)) {
      actions.unshift(el('button', {class: 'ghost', onclick: () => {
        closeModal(); returnDlg(o);
      }}, t('rma.request')));
    }
    openModal(t('detail.title', {orderNo: o.order_no}), body, actions);
  }

  // ---------------------------------------------------------------- 客服工单
  const TICKET_LABEL = s => {
    const k = `support.status.${s}`;
    return t(k) === k ? s : t(k);
  };
  const PRIORITY_LABEL = p => {
    const k = `support.priority.${p}`;
    return t(k) === k ? p : t(k);
  };

  function messageList(msgs) {
    const box = el('div', {style: 'max-height:46vh;overflow:auto'});
    for (const m of msgs || []) {
      const mine = m.author_kind !== 'agent';
      box.appendChild(el('div', {
        style: 'padding:8px 0;border-bottom:1px solid rgba(128,128,128,.14)'},
        el('div', {style: 'display:flex;gap:8px;align-items:center'},
          el('strong', {}, mine ? t('support.you')
            : (m.author_name || t('support.agent'))),
          el('span', {class: 'spacer', style: 'flex:1'}),
          el('span', {class: 'dim'}, I18n.dateTime(m.created_at))),
        el('p', {style: 'margin:4px 0;white-space:pre-wrap'}, m.body)));
    }
    // 挂载后滚到底部，长对话直接停在最新消息
    requestAnimationFrame(() => { box.scrollTop = box.scrollHeight; });
    return box;
  }

  async function supportDlg() {
    let data = {tickets: []};
    try { data = await api('/support/tickets?limit=50'); }
    catch (e) { toast(e.message, 'error'); return; }
    const list = el('div', {});
    if (!data.tickets.length) {
      list.appendChild(el('p', {class: 'dim'}, t('support.empty')));
    }
    for (const tk of data.tickets) {
      list.appendChild(el('div', {
        style: 'padding:8px 0;border-bottom:1px solid rgba(128,128,128,.18);' +
               'cursor:pointer',
        onclick: () => { closeModal(); ticketThreadDlg(tk.id); }},
        el('div', {style: 'display:flex;gap:8px;align-items:center'},
          el('strong', {}, tk.subject),
          el('span', {class: 'badge'}, TICKET_LABEL(tk.status)),
          tk.priority !== 'normal'
            ? el('span', {class: 'badge'}, PRIORITY_LABEL(tk.priority)) : null,
          el('span', {class: 'spacer', style: 'flex:1'}),
          el('span', {class: 'dim'},
            t('support.messages', {n: tk.message_count}))),
        el('p', {class: 'dim', style: 'margin:4px 0'},
          (tk.order_no ? `${t('support.relatedOrder')}: ${tk.order_no} · ` : '') +
          t('support.lastReply', {time: I18n.dateTime(tk.last_reply_at)}))));
    }
    openModal(t('support.myTickets'), el('div', {}, list), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.close')),
      el('button', {onclick: () => { closeModal(); newTicketDlg(); }},
        t('support.newTicket')),
    ]);
  }

  async function newTicketDlg(order = null) {
    const subject = el('input', {type: 'text',
      placeholder: t('support.subjectPh')});
    const body = el('textarea', {rows: '5',
      placeholder: t('support.messagePh')});
    const priority = el('select', {},
      ...['low', 'normal', 'high', 'urgent'].map(p =>
        el('option', {value: p, selected: p === 'normal'},
          PRIORITY_LABEL(p))));

    // 关联订单：跨境客服绝大多数问题都是「我的包裹在哪」，让买家直接选
    const orderSel = el('select', {},
      el('option', {value: ''}, t('support.noOrder')));
    if (!order) {
      try {
        for (const o of ((await api('/shop/orders')).orders || []).slice(0, 30)) {
          orderSel.appendChild(el('option', {value: o.id}, o.order_no));
        }
      } catch (_) { /* 订单拉不到不该挡住报修 */ }
    } else {
      orderSel.appendChild(el('option', {value: order.id, selected: true},
        order.order_no));
    }

    openModal(t('support.newTicket'), el('div', {class: 'form'},
      field(t('support.subject') + ' *', subject),
      field(t('support.relatedOrder'), orderSel),
      field(t('support.priority'), priority),
      field(t('support.message') + ' *', body)), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.cancel')),
      el('button', {onclick: async () => {
        if (!subject.value.trim() || !body.value.trim()) {
          toast(t('addr.requiredFields'), 'error'); return;
        }
        try {
          const tk = await api('/support/tickets', {method: 'POST',
            body: JSON.stringify({
              subject: subject.value.trim(), body: body.value.trim(),
              priority: priority.value,
              order_id: orderSel.value || null})});
          toast(t('support.created'), 'success');
          closeModal(); ticketThreadDlg(tk.id);
        } catch (e) { toast(e.message, 'error'); }
      }}, t('support.submit')),
    ]);
  }

  async function ticketThreadDlg(ticketId) {
    let tk;
    try { tk = await api(`/support/tickets/${ticketId}`); }
    catch (e) { toast(e.message, 'error'); return; }
    const reply = el('textarea', {rows: '3',
      placeholder: t('support.replyPh')});
    const isClosed = tk.status === 'closed';

    const actions = [
      el('button', {class: 'ghost', onclick: () => {
        closeModal(); supportDlg();
      }}, t('common.back')),
    ];
    if (isClosed) {
      actions.push(el('button', {onclick: async () => {
        try {
          await api(`/support/tickets/${tk.id}/status`, {method: 'POST',
            body: JSON.stringify({status: 'open'})});
          toast(t('support.reopened'), 'success');
          closeModal(); ticketThreadDlg(tk.id);
        } catch (e) { toast(e.message, 'error'); }
      }}, t('support.reopen')));
    } else {
      actions.push(el('button', {class: 'ghost', onclick: async () => {
        if (!await confirmDlg(t('support.closeConfirm'))) return;
        try {
          await api(`/support/tickets/${tk.id}/close`, {method: 'POST'});
          toast(t('support.closed'), 'success');
          closeModal(); supportDlg();
        } catch (e) { toast(e.message, 'error'); }
      }}, t('support.close')));
      actions.push(el('button', {onclick: async () => {
        if (!reply.value.trim()) return;
        try {
          await api(`/support/tickets/${tk.id}/messages`, {method: 'POST',
            body: JSON.stringify({body: reply.value.trim()})});
          toast(t('support.replySent'), 'success');
          closeModal(); ticketThreadDlg(tk.id);
        } catch (e) { toast(e.message, 'error'); }
      }}, t('support.reply')));
    }

    openModal(tk.subject, el('div', {},
      el('div', {class: 'toolbar', style: 'margin-bottom:6px'},
        el('span', {class: 'badge'}, TICKET_LABEL(tk.status)),
        tk.order_no
          ? el('code', {}, `${t('support.relatedOrder')} ${tk.order_no}`) : null),
      messageList(tk.messages),
      // 关单后仍显示输入框却发不出去，会让人以为消息已经送达
      isClosed ? el('p', {class: 'dim'}, t('support.closedHint'))
               : el('div', {class: 'form'}, field(t('support.reply'), reply))),
      actions);
  }

  function guestSupportDlg(orderNo = '', token = '') {
    const noInp = el('input', {type: 'text', value: orderNo,
      placeholder: 'SHOP-...'});
    const tkInp = el('input', {type: 'text', value: token});
    const subject = el('input', {type: 'text',
      placeholder: t('support.subjectPh')});
    const body = el('textarea', {rows: '4',
      placeholder: t('support.messagePh')});
    const result = el('div', {});
    // 已查到的工单：查到之后提交=追问，避免主题残留被误判成开新单
    let current = null;

    const creds = () => ({order_no: noInp.value.trim(),
                          token: tkInp.value.trim()});

    async function render(tk) {
      current = tk;
      result.replaceChildren(
        el('div', {class: 'toolbar', style: 'margin:6px 0'},
          el('strong', {}, tk.subject),
          el('span', {class: 'badge'}, TICKET_LABEL(tk.status))),
        messageList(tk.messages));
      subject.value = '';
      if (subject.parentElement) subject.parentElement.style.display = 'none';
    }

    async function lookup() {
      const c = creds();
      if (!c.order_no || !c.token) return;
      try {
        render(await api('/support/guest/tickets/lookup',
          {method: 'POST', body: JSON.stringify(c)}));
      } catch (e) {
        result.replaceChildren(el('p', {class: 'dim'},
          e.status === 404 ? t('support.guestNoTicket') : e.message));
      }
    }

    openModal(t('support.guestLookup'), el('div', {class: 'form'},
      el('p', {class: 'dim'}, t('support.guestHint')),
      field(t('support.orderNo') + ' *', noInp),
      field(t('support.token') + ' *', tkInp),
      el('p', {class: 'dim'}, t('support.guestNewHint')),
      field(t('support.subject'), subject),
      field(t('support.message'), body),
      result), [
      el('button', {class: 'ghost', onclick: closeModal}, t('common.close')),
      el('button', {class: 'ghost', onclick: lookup}, t('support.guestLookup')),
      el('button', {onclick: async () => {
        const c = creds();
        if (!c.order_no || !c.token || !body.value.trim()) {
          toast(t('addr.requiredFields'), 'error'); return;
        }
        // 已查到工单一律追问；未查到时有主题开新单、无主题按追问处理
        // （后端会在无工单时返回 404，提示该订单下没有工单）
        const hasNew = !current && subject.value.trim();
        try {
          const tk = hasNew
            ? await api('/support/guest/tickets', {method: 'POST',
                body: JSON.stringify({...c, subject: subject.value.trim(),
                                      body: body.value.trim()})})
            : await api('/support/guest/tickets/reply', {method: 'POST',
                body: JSON.stringify({...c, body: body.value.trim()})});
          toast(t(hasNew ? 'support.created' : 'support.replySent'), 'success');
          body.value = '';
          render(tk);
        } catch (e) { toast(e.message, 'error'); }
      }}, t('support.submit')),
    ]);
  }

  return {show, openProduct, support: supportDlg, guestSupport: guestSupportDlg};
})();
