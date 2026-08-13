/* === 跨境商城国际化：多语言字典 + Intl 本地化格式 ===
   设计参考 new-api：英文内置兜底，其余语种放 /js/locales/<code>.js 按需懒加载，
   语言选择持久化到 localStorage，未选择时按浏览器语言自动匹配。
   国家名 / 货币 / 日期一律交给浏览器 Intl，避免为每种语言重复维护这些词表。 */
const I18n = (() => {
  const STORE_KEY = 'shop_lang';
  // 覆盖商城可配送地区的主要市场语言；新增语种只需在此登记并放入 locales/<code>.js
  const LOCALES = [
    {code: 'en', name: 'English'},
    {code: 'zh-CN', name: '简体中文'},
    {code: 'zh-TW', name: '繁體中文'},
    {code: 'ja', name: '日本語'},
    {code: 'ko', name: '한국어'},
    {code: 'de', name: 'Deutsch'},
    {code: 'fr', name: 'Français'},
    {code: 'es', name: 'Español'},
    {code: 'pt', name: 'Português'},
    {code: 'it', name: 'Italiano'},
    {code: 'nl', name: 'Nederlands'},
    {code: 'ru', name: 'Русский'},
    {code: 'pl', name: 'Polski'},
    {code: 'sv', name: 'Svenska'},
    {code: 'tr', name: 'Türkçe'},
    {code: 'ar', name: 'العربية'},
    {code: 'th', name: 'ไทย'},
    {code: 'vi', name: 'Tiếng Việt'},
    {code: 'id', name: 'Bahasa Indonesia'},
    {code: 'hi', name: 'हिन्दी'},
  ];
  const RTL = new Set(['ar', 'he', 'fa', 'ur']);
  const codes = new Set(LOCALES.map(l => l.code));

  /* ---------- 英文词条（内置兜底，也是其它语言的翻译基准） ---------- */
  const EN = {
    'brand.name': 'MAP Shop',
    'brand.tagline': 'Cross-border store',
    'meta.title': 'MAP Shop · Cross-Border Store',
    'meta.description': 'MAP cross-border store: first-party physical goods, worldwide shipping, live tracking and secure payment.',

    'nav.home': 'Home',
    'nav.about': 'About Us',
    'nav.shop': 'Products',
    'nav.orders': 'My Orders',
    'hero.eyebrow': 'First-party cross-border store',
    'hero.title': 'Cross-Border Store',
    'hero.subtitle': 'First-party goods · Worldwide shipping · Live tracking · Secure payment',
    'hero.cta': 'Shop now',
    'hero.ctaOrders': 'Track order',
    'hero.ctaService': 'Our Service →',
    'hero.ctaAbout': 'Learn more',
    'hero.quote': 'Get 10% OFF →',
    'hero2.eyebrow': 'From catalog to doorstep',
    'hero2.title': 'Shop worldwide with confidence',
    'hero2.subtitle': 'Transparent shipping quotes, prepaid taxes where available, and live tracking from dispatch to doorstep.',
    'top.support': 'support@metaflowing.com',

    'trust.payments': 'Accepted payments: Visa, Mastercard, Amex, Stripe',
    'trust.secure': 'Secure Stripe checkout',
    'trust.returns': 'Easy returns on eligible orders',

    'inquiry.title': 'First order 10% OFF',
    'inquiry.hint': 'Enter your email to unlock welcome coupon WELCOME10.',
    'inquiry.submit': 'Get my coupon',
    'inquiry.sent': 'Coupon ready — use {code} at checkout.',
    'inquiry.email': '* Email',
    'inquiry.emailPh': 'Please enter your email address',
    'inquiry.codeHint': 'Your code: {code}',

    'about.eyebrow': 'Our Introduction',
    'about.title': 'We’re committed to cross-border excellence',
    'about.body': 'Shop first-party goods with transparent shipping quotes, prepaid taxes where available, and live tracking from dispatch to doorstep.',
    'about.point1': 'First-party catalog, quality controlled',
    'about.point2': 'Live shipment tracking',
    'about.point3': 'Secure Stripe & Waffo checkout',
    'about.statLabel': 'Languages supported',
    'about.emergency': 'Support',

    'gallery.eyebrow': 'What you get',
    'gallery.title': 'Built for cross-border buyers',
    'gallery.1.title': 'Global shipping',
    'gallery.1.body': 'Zone-based rates worldwide',
    'gallery.2.title': 'Secure checkout',
    'gallery.2.body': 'Stripe & Waffo payments',
    'gallery.3.title': 'Live tracking',
    'gallery.3.body': 'Carrier events to your door',
    'gallery.4.title': 'Buyer support',
    'gallery.4.body': 'Refunds & address book',

    'products.eyebrow': 'Our catalog',
    'products.title': 'Featured products',
    'products.subtitle': 'Browse the live catalog — buy now or add to cart for combined shipping.',

    'offer.eyebrow': 'What we offer',
    'offer.title': 'Your trusted cross-border shopping experts',
    'offer.body': 'We combine first-party goods, destination-aware shipping, and secure checkout so international buyers can order with confidence.',
    'offer.cta': 'Browse products →',

    'features.eyebrow': 'Everything included',
    'features.title': 'Choose from services that meet your needs',
    'features.subtitle': 'Built for cross-border shopping — from browse to delivery.',
    'feature.ship.title': 'Global shipping zones',
    'feature.ship.body': 'Destination-based quotes with first-item, add-on, and weight tiers.',
    'feature.track.title': 'Live tracking',
    'feature.track.body': 'Follow carrier events from shipped to delivered on your order page.',
    'feature.pay.title': 'Secure payment',
    'feature.pay.body': 'Physical goods via Stripe Checkout; digital goods via Waffo.',
    'feature.support.title': 'Buyer support',
    'feature.support.body': 'Refund requests, address book, and order history in one place.',
    'feature.trust.title': 'Quality controlled',
    'feature.trust.body': 'First-party catalog with quality control and stock visibility.',
    'feature.eng.title': 'Reliable at scale',
    'feature.eng.body': 'Platform logistics adapters keep tracking reliable at scale.',

    'call.title': 'Questions about an order? Email us.',

    'projects.eyebrow': 'Coverage',
    'projects.title': 'Where we ship and what we support',
    'projects.1': 'North America shipping lanes',
    'projects.2': 'Europe duty-aware checkout',
    'projects.3': 'APAC last-mile tracking',
    'projects.4': 'Digital goods via Waffo',

    'news.eyebrow': 'Before you order',
    'news.title': 'How it works',
    'news.1.title': 'How zone-based shipping keeps quotes fair',
    'news.1.body': 'Weight tiers and destination zones mean a mug and a display no longer share the same freight.',
    'news.2.title': 'Live tracking from warehouse to doorstep',
    'news.2.body': 'Carrier events surface on your order timeline as soon as a shipment is dispatched.',
    'news.3.title': 'Secure checkout for physical & digital goods',
    'news.3.body': 'Stripe powers physical checkout; Waffo handles digital goods with dynamic pricing.',

    'banner.eyebrow': 'Let’s start',
    'banner.title': 'Ready to order?',
    'banner.body': 'Pick a product, confirm your destination, and checkout in minutes.',
    'banner.cta': 'Get Started Now →',

    'footer.products': 'All Products',
    'footer.orders': 'Orders & Tracking',
    'footer.terms': 'Terms of Service',
    'footer.privacy': 'Privacy Policy',
    'footer.support': 'Support',
    'footer.language': 'Language',
    'footer.explore': 'Explore',
    'footer.contact': 'Get in touch',
    'footer.hours': 'Business hours',
    'footer.blurb': 'MAP Shop is the first-party cross-border storefront for the Multi-Agent Platform — physical goods, worldwide shipping, and secure checkout.',

    'common.cancel': 'Cancel',
    'common.confirm': 'Confirm',
    'common.close': 'Close',
    'common.save': 'Save',
    'common.back': 'Back',
    'common.delete': 'Delete',
    'common.edit': 'Edit',
    'common.submit': 'Submit',
    'common.refresh': 'Refresh',
    'common.apply': 'Apply',
    'common.optional': '(optional)',
    'common.default': 'Default',
    'common.confirmTitle': 'Please confirm',
    'common.noData': 'No data',
    'common.loginRequired': 'Please sign in first',
    'common.rateLimited': 'Too many requests, please slow down',

    'auth.signIn': 'Sign in',
    'auth.signUp': 'Sign up',
    'auth.signOut': 'Sign out',
    'auth.signedIn': 'Signed in',
    'auth.email': 'Email',
    'auth.password': 'Password',
    'auth.code': 'Verification code',
    'auth.codePlaceholder': 'Emailed code',
    'auth.sendCode': 'Send code',
    'auth.codeHint': 'Sign-up requires an emailed verification code',
    'auth.needEmailFirst': 'Enter your email address first',
    'auth.codeSent': 'Code sent — valid for {minutes} min',
    'auth.needEmailPassword': 'Enter both email and password',
    'auth.registerTitle': 'Create account',
    'auth.registerSubmit': 'Sign up & continue',
    'auth.registered': 'Account created, signing you in',
    'auth.toSignIn': 'Already have an account? Sign in',
    'auth.toSignUp': 'No account yet? Sign up',

    'status.pending_payment': 'Awaiting payment',
    'status.paid': 'Paid',
    'status.partially_shipped': 'Partially shipped',
    'status.shipped': 'Shipped',
    'status.delivered': 'Delivered',
    'status.cancelled': 'Cancelled',
    'status.partially_refunded': 'Partially refunded',
    'status.refunded': 'Refunded',
    'status.in_transit': 'In transit',
    'status.out_for_delivery': 'Out for delivery',
    'status.exception': 'Exception',
    'status.returned': 'Returned',

    'catalog.title': 'Cross-Border Store',
    'catalog.subtitle': 'First-party · Worldwide shipping · Live tracking',
    'catalog.search': 'Search products',
    'catalog.empty': 'No products available yet',
    'catalog.noMatch': 'No matching products',
    'catalog.buy': 'Buy now',
    'catalog.addToCart': 'Add to cart',
    'catalog.outOfStock': 'Out of stock',
    'catalog.lowStock': 'Only {n} left',
    'catalog.allCategories': 'All products',
    'catalog.priceFrom': 'from {amount}',
    'catalog.details': 'Details',
    'cat.drinkware': 'Drinkware',
    'cat.bags': 'Bags',
    'cat.accessories': 'Accessories',
    'cat.consumer-electronics': 'Consumer Electronics',
    'cat.home-garden': 'Home & Garden',
    'cat.apparel': 'Apparel & Accessories',
    'cat.bags-cases': 'Bags & Cases',
    'cat.beauty-care': 'Beauty & Personal Care',
    'cat.sports-outdoors': 'Sports & Outdoors',
    'cat.toys-hobbies': 'Toys & Hobbies',
    'cat.auto-accessories': 'Vehicle Parts & Accessories',
    'cat.jewelry-watches': 'Jewelry & Watches',
    'cat.office-school': 'Office & School Supplies',
    'cat.tools-hardware': 'Tools & Hardware',
    'cat.pet-supplies': 'Pet Supplies',

    'home.categoryEyebrow': 'Browse the catalog',
    'home.categoryTitle': 'Shop by category',
    'home.categorySub': 'Find what you need across our first-party categories',
    'home.promoTitle': 'Promotions',
    'home.promoSub': 'Limited-time deals and member perks',
    'home.promoEyebrow': 'Limited-time deals',
    'home.trendingTitle': 'Trending now',
    'home.trendingSub': 'Best-sellers loved by shoppers worldwide',
    'home.trendingEyebrow': 'Best-sellers',
    'home.flashTitle': 'Flash sale',
    'home.flashBody': 'Up to 50% off selected items — ends soon',
    'home.newTitle': 'New customer deal',
    'home.newBody': 'Take 10% off your first order with WELCOME10',
    'home.brandTitle': 'Brand day',
    'home.brandBody': 'Extra savings on featured brands this week',
    'home.endsIn': 'Ends in',
    'home.viewAll': 'View all',
    'home.shopCategory': 'Shop {name}',
    'home.emptyHint': 'Catalog data will appear here once connected',

    'variant.choose': 'Choose an option',
    'variant.required': 'Please choose an option first',
    'variant.soldOut': 'Sold out',
    'variant.pick': 'Options',

    'review.title': 'Customer reviews',
    'review.none': 'No reviews yet — be the first to review this product',
    'review.count': '{n} reviews',
    'review.write': 'Write a review',
    'review.writeFor': 'Review {name}',
    'review.rating': 'Rating',
    'review.headline': 'Headline',
    'review.body': 'Your review',
    'review.bodyPlaceholder': 'How did it work out for you?',
    'review.displayName': 'Display name',
    'review.displayNameHint': 'Shown publicly; leave blank to use your email prefix',
    'review.submitted': 'Thanks! Your review will appear once approved',
    'review.pendingNote': 'Awaiting approval',
    'review.rejectedNote': 'Not approved',
    'review.sellerReply': 'Seller reply',
    'review.nothingToReview': 'Nothing to review yet — reviews open once an order is delivered',
    'review.myReviews': 'My reviews',

    'guest.email': 'Email for order updates',
    'guest.emailHint': 'We will send the receipt and tracking here',
    'guest.emailRequired': 'Enter a valid email address',
    'guest.saveLink': 'Save your order link',
    'guest.tokenNote': 'This is the only time we show this link. Save it to track your order without an account.',
    'guest.copyLink': 'Copy link',
    'guest.copied': 'Link copied',
    'guest.lookup': 'Track a guest order',
    'guest.lookupHint': 'Enter the order number and the token from your confirmation',
    'guest.orderNo': 'Order number',
    'guest.token': 'Access token',
    'guest.lookupSubmit': 'Find order',
    'guest.claim': 'Link this order to my account',
    'guest.claimed': 'Order linked to your account',
    'guest.signInToClaim': 'Sign in first to link this order to your account',

    'cart.button': 'Cart ({n})',
    'cart.title': 'Cart ({n} items)',
    'cart.empty': 'Your cart is empty — go pick something out',
    'cart.emptyShort': 'Your cart is empty',
    'cart.added': 'Added to cart: {name}',
    'cart.maxReached': 'Maximum quantity reached for this item',
    'cart.outOfStock': 'This item is out of stock',
    'cart.subtotal': 'Items subtotal:',
    'cart.shippingNote': 'Shipping is calculated at checkout by destination; combined orders pay the first-item fee only once',
    'cart.keepShopping': 'Keep shopping',
    'cart.checkout': 'Checkout',
    'cart.checkoutTitle': 'Cart checkout',

    'addr.country': 'Destination country',
    'addr.countryPick': 'Select destination country',
    'addr.name': 'Recipient',
    'addr.phone': 'Phone',
    'addr.state': 'State / Province',
    'addr.city': 'City',
    'addr.line1': 'Address line 1',
    'addr.line1Hint': 'Street and number',
    'addr.line2': 'Address line 2',
    'addr.zip': 'Postal code',
    'addr.book': 'Address book',
    'addr.bookTitle': 'My addresses',
    'addr.bookPick': 'Pick from address book (optional)',
    'addr.bookEmpty': 'No saved addresses yet',
    'addr.add': 'Add address',
    'addr.addTitle': 'New shipping address',
    'addr.editTitle': 'Edit address',
    'addr.setDefault': 'Set as default',
    'addr.saveToBook': 'Save to address book',
    'addr.saved': 'Address saved',
    'addr.deleted': 'Address deleted',
    'addr.deleteConfirm': 'Delete address “{name}”?',
    'addr.requiredFields': 'Please complete all required fields',
    'addr.requiredShipping': 'Please complete all required shipping fields',

    'coupon.label': 'Coupon',
    'coupon.placeholder': 'Coupon code (optional)',
    'coupon.hint': 'Physical-goods orders only; revalidated when the order is placed',
    'coupon.needCode': 'Enter a coupon code',
    'coupon.applied': '✓ {amount} off',

    'checkout.title': 'Checkout — {name}',
    'checkout.qty': 'Quantity',
    'checkout.quoteHint': 'Shipping is quoted once you pick a country',
    'checkout.quote': 'Shipping {fee} ({zone}) · Subtotal {subtotal} · Total {total}',
    'checkout.quoteDiscount': ' · Coupon −{amount}',
    'checkout.tax': ' · Tax {amount}',
    'checkout.duty': ' · Duty {amount}',
    'checkout.taxIncluded': ' · incl. tax {amount}',
    'checkout.dutyOnDelivery': 'Customs charges of about {amount} are payable to the carrier on delivery.',
    'checkout.dutyPrepaid': 'Taxes and duties are prepaid — nothing more to pay on delivery.',
    'checkout.unavailable': 'Not shippable to this region: {error}',
    'checkout.unavailableCart': 'Not shippable to this region (or zone conflict): {error}',
    'checkout.submit': 'Place order & pay',
    'checkout.created': 'Order {orderNo} created — {amount} due',

    'orders.title': 'My Orders',
    'orders.allStatus': 'All statuses',
    'orders.allShipment': 'All shipping states',
    'orders.backToShop': 'Back to shop',
    'orders.empty': 'No orders yet — go browse the shop',
    'orders.emptyFiltered': 'No orders match this filter',
    'orders.no': 'Order',
    'orders.items': 'Items',
    'orders.amount': 'Amount',
    'orders.status': 'Status',
    'orders.shipping': 'Shipping:',
    'orders.placedAt': 'Placed',
    'orders.actions': 'Actions',
    'orders.pay': 'Pay now',
    'orders.cancel': 'Cancel',
    'orders.confirmReceipt': 'Confirm receipt',
    'orders.requestRefund': 'Request refund',
    'orders.withdrawRefund': 'Withdraw refund',
    'orders.detail': 'Details / Tracking',
    'orders.alreadyPaid': 'This order is already paid',
    'orders.checkoutFailed': 'Could not open checkout, please retry',
    'orders.cancelConfirm': 'Cancel order {orderNo}? Stock will be restored.',
    'orders.cancelled': 'Order cancelled',
    'orders.receiptConfirm': 'Confirm you received order {orderNo}?',
    'orders.receiptDone': 'Receipt confirmed — thank you',

    'refund.pending': 'Refund under review',
    'refund.approved': 'Refunded',
    'refund.rejected': 'Refund rejected',
    'refund.withdrawn': 'Refund withdrawn',
    'refund.title': 'Request refund — {orderNo} ({amount})',
    'refund.note': 'Refunds return to the original payment method. Unshipped orders restock automatically once approved.',
    'refund.reason': 'Reason for the refund',
    'refund.reasonPlaceholder': 'e.g. changed my mind / wrong address',
    'refund.submitted': 'Refund request submitted — awaiting review',
    'refund.withdrawConfirm': 'Withdraw the refund request for {orderNo}? You can submit a new one afterwards.',
    'refund.withdrawnToast': 'Refund request withdrawn',
    'refund.amountLabel': 'Refund amount',
    'refund.amountFull': 'Full amount ({amount})',
    'refund.amountPartial': 'Partial amount',
    'refund.amountHint': 'Partial requests are reviewed by the team; keep the full amount if unsure',
    'refund.amountInvalid': 'Refund amount must be between 0 and the order total',

    'rma.request': 'Return item',
    'rma.title': 'Return request — {orderNo}',
    'rma.reason': 'Why are you returning this?',
    'rma.reasonPlaceholder': 'e.g. wrong size / arrived damaged',
    'rma.whichItems': 'What are you sending back?',
    'rma.wholeOrder': 'Everything in this order',
    'rma.pickItems': 'Only some items',
    'rma.qty': 'Qty',
    'rma.submitted': 'Return request submitted — we will send return instructions once approved',
    'rma.myReturns': 'My returns',
    'rma.none': 'No return requests',
    'rma.rmaNo': 'RMA',
    'rma.returnAddress': 'Return address',
    'rma.shipBack': 'Enter return tracking',
    'rma.carrier': 'Carrier',
    'rma.trackingNo': 'Tracking number',
    'rma.shipped': 'Return tracking saved',
    'rma.cancel': 'Cancel return',
    'rma.cancelConfirm': 'Cancel return {rmaNo}?',
    'rma.cancelled': 'Return cancelled',
    'rma.refundAmount': 'Refund on receipt',
    'rma.status.requested': 'Awaiting approval',
    'rma.status.approved': 'Approved — ship it back',
    'rma.status.shipped': 'On its way back',
    'rma.status.received': 'Received at warehouse',
    'rma.status.refunded': 'Refunded',
    'rma.status.rejected': 'Declined',
    'rma.status.cancelled': 'Cancelled',
    'rma.awaitingAddress': 'We will send the return address once approved',

    'support.title': 'Support',
    'support.myTickets': 'My tickets',
    'support.newTicket': 'Contact support',
    'support.subject': 'Subject',
    'support.subjectPh': 'Briefly, what is this about?',
    'support.message': 'Message',
    'support.messagePh': 'Describe the problem, including anything you have already tried',
    'support.priority': 'Priority',
    'support.relatedOrder': 'Related order',
    'support.noOrder': 'Not about a specific order',
    'support.submit': 'Send',
    'support.created': 'Ticket sent — we will reply by email',
    'support.empty': 'No tickets yet',
    'support.reply': 'Reply',
    'support.replyPh': 'Write a reply',
    'support.replySent': 'Reply sent',
    'support.close': 'Close ticket',
    'support.closeConfirm': 'Close this ticket? You can reopen it later.',
    'support.closed': 'Ticket closed',
    'support.reopen': 'Reopen',
    'support.reopened': 'Ticket reopened',
    'support.resolve': 'Mark resolved',
    'support.resolved': 'Marked resolved',
    'support.agent': 'Support',
    'support.you': 'You',
    'support.messages': '{n} messages',
    'support.lastReply': 'Last reply {time}',
    'support.guestLookup': 'Find my ticket',
    'support.guestHint': 'Ordered without an account? Use your order number and lookup token.',
    'support.guestNewHint': 'No ticket yet? Fill in the subject and message, then submit to create one.',
    'support.guestNoTicket': 'No ticket found for that order',
    'support.orderNo': 'Order number',
    'support.token': 'Lookup token',
    'support.closedHint': 'This ticket is closed. Reopen it to keep the conversation.',
    'support.priority.low': 'Low',
    'support.priority.normal': 'Normal',
    'support.priority.high': 'High',
    'support.priority.urgent': 'Urgent',
    'support.status.open': 'Awaiting reply',
    'support.status.pending_customer': 'Awaiting your reply',
    'support.status.resolved': 'Resolved',
    'support.status.closed': 'Closed',

    'detail.title': 'Order {orderNo}',
    'detail.status': 'Status:',
    'detail.paidAt': 'paid {time}',
    'detail.amount': 'Amount:',
    'detail.shippingFee': 'shipping',
    'detail.discount': 'discount',
    'detail.tax': 'tax',
    'detail.taxNote': 'Taxes and duties were prepaid at checkout.',
    'detail.dutyNote': 'Customs charges of about {amount} are payable to the carrier on delivery.',
    'detail.shipTo': 'Ship to:',
    'detail.items': 'Items',
    'detail.tracking': 'Tracking ({carrier} · {trackingNo})',
    'detail.noEvents': 'No tracking events yet — check back later',
    'detail.notShipped': 'Not shipped yet; tracking will appear here once dispatched',

    /* AI 采购助手 */
    'ai.title': 'AI Procurement Assistant',
    'ai.subtitle': 'One-stop smart service · Always here to help',
    'ai.greeting': 'Make procurement simple',
    'ai.tagline': 'One-stop smart service · Always here to help',
    'ai.qa.image': 'Image search',
    'ai.qa.list': 'List pick',
    'ai.qa.compare': 'Compare',
    'ai.qa.trend': 'Price trend',
    'ai.tryAsk': 'Try asking',
    'ai.sg.screen': 'What is a Mac screen made of?',
    'ai.sg.list': 'Recommended list for office admins',
    'ai.sg.ai': 'Hardware list for AI compute setup',
    'ai.placeholder': 'Type your question / procurement needs…',
    'ai.prompt.image': 'I have a product image — please help me find similar items',
    'ai.prompt.list': 'Help me draft a recommended procurement list',
    'ai.prompt.compare': 'Compare the differences between two products',
    'ai.prompt.trend': 'Show me the historical price trend',
    'ai.errorGeneric': 'Service temporarily unavailable, please retry.',
    'ai.errorNetwork': 'Network error, please check your connection.',
  };

  const dicts = {en: EN};
  const loading = {};
  let current = 'en';
  const listeners = [];

  const base = code => (code || '').split('-')[0];

  /** 把 navigator 语言映射到已支持的语种（先精确匹配，再按主语言匹配）。
   * 仅跳过中文浏览器：商品描述全英文，中文 UI 与之冲突更难看；
   * 日韩（ja/ko）有完整翻译，应该用本地语言；ja/ko/zh-TW 不在跳过列表。
   * zh-CN 等语种仍在下拉里可选，用户可手动切回。*/
  function detect() {
    const saved = localStorage.getItem(STORE_KEY);
    if (saved && codes.has(saved)) return saved;
    const skip = c => /^zh(-|_|$)/i.test(c);
    for (const raw of (navigator.languages || [navigator.language || 'en'])) {
      if (!raw || skip(raw)) continue;
      const tag = raw.replace('_', '-');
      if (codes.has(tag)) return tag;
      const hit = LOCALES.find(l => base(l.code) === base(tag));
      if (hit) return hit.code;
    }
    return 'en';
  }

  /** 懒加载语种脚本；重复调用共享同一个 Promise，载入失败静默回落英文。 */
  function load(code) {
    if (code === 'en' || dicts[code]) return Promise.resolve();
    if (loading[code]) return loading[code];
    loading[code] = new Promise(resolve => {
      const s = document.createElement('script');
      s.src = `/js/locales/${code}.js`;
      s.async = true;
      s.onload = s.onerror = () => resolve();
      document.head.appendChild(s);
    });
    return loading[code];
  }

  function register(code, dict) { dicts[code] = dict; }

  /** 查词：当前语种 → 主语言 → 英文 → key 本身。 */
  function lookup(key) {
    for (const c of [current, base(current), 'en']) {
      const d = dicts[c];
      if (d && d[key] != null) return d[key];
    }
    return key;
  }

  function t(key, vars) {
    const raw = lookup(key);
    if (!vars) return raw;
    return raw.replace(/\{(\w+)\}/g, (m, k) => vars[k] != null ? vars[k] : m);
  }

  function applyDocument() {
    const el = document.documentElement;
    el.setAttribute('lang', current);
    el.setAttribute('dir', RTL.has(base(current)) ? 'rtl' : 'ltr');
  }

  async function setLocale(code, {persist = true} = {}) {
    if (!codes.has(code)) code = 'en';
    await load(code);
    current = code;
    if (persist) localStorage.setItem(STORE_KEY, code);
    applyDocument();
    for (const fn of listeners) {
      try { fn(code); } catch (_) { /* 单个订阅者出错不影响其它 */ }
    }
  }

  const onChange = fn => { listeners.push(fn); };

  /* ---------- Intl 本地化格式（无需逐语种维护词表） ---------- */
  const money = (cents, currency = 'USD') => {
    const value = (Number(cents) || 0) / 100;
    try {
      return new Intl.NumberFormat(current, {
        style: 'currency', currency: (currency || 'USD').toUpperCase(),
      }).format(value);
    } catch (_) {
      return `${currency} ${value.toFixed(2)}`;
    }
  };

  const dateTime = iso => {
    if (!iso) return '—';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return '—';
    try {
      return new Intl.DateTimeFormat(current, {
        dateStyle: 'medium', timeStyle: 'short',
      }).format(d);
    } catch (_) { return d.toISOString(); }
  };

  const country = cc => {
    const code = (cc || '').toUpperCase();
    if (code.length !== 2) return code;
    try {
      return new Intl.DisplayNames([current], {type: 'region'}).of(code) || code;
    } catch (_) { return code; }
  };

  /** 语言下拉选择器；切换后回调交由调用方重渲染。 */
  function selector(onPicked) {
    const sel = document.createElement('select');
    sel.className = 'mini';
    sel.setAttribute('aria-label', t('footer.language'));
    for (const l of LOCALES) {
      const opt = document.createElement('option');
      opt.value = l.code;
      opt.textContent = l.name;
      if (l.code === current) opt.selected = true;
      sel.appendChild(opt);
    }
    sel.addEventListener('change', async () => {
      await setLocale(sel.value);
      if (onPicked) onPicked(sel.value);
    });
    return sel;
  }

  const init = () => setLocale(detect(), {persist: false});

  return {LOCALES, t, register, setLocale, init, onChange, selector,
          money, dateTime, country, locale: () => current};
})();

/* 全局短别名：视图层直接写 t('key')；fmtTime 供未加载 api.js 的门面页使用 */
const t = (key, vars) => I18n.t(key, vars);
if (typeof window !== 'undefined' && typeof window.fmtTime !== 'function') {
  window.fmtTime = iso => I18n.dateTime(iso);
}
