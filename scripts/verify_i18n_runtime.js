/* 在真实 JS 引擎里跑一遍商城 i18n：验证 t() 取词、占位符插值、Intl 本地化格式、
   RTL 切换，以及每个语种文件都能被 i18n.js 的 register 正确接收。

   静态词条校验在 tests/test_shop_i18n.py；这里补的是"真跑一遍"才能发现的问题
   （语法错误、注册时机、Intl 输出）。用法：node scripts/verify_i18n_runtime.js */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.resolve(__dirname, '..', 'app', 'static', 'js');

// 模拟浏览器环境
const store = {};
const sandbox = {
  localStorage: {
    getItem: k => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: k => { delete store[k]; },
  },
  navigator: {languages: ['de-DE', 'de']},
  document: {
    documentElement: {
      attrs: {},
      setAttribute(k, v) { this.attrs[k] = v; },
      getAttribute(k) { return this.attrs[k]; },
    },
    createElement: () => ({
      setAttribute() {}, appendChild() {}, addEventListener() {},
      set className(v) {}, get className() { return ''; },
    }),
    head: {appendChild() {}},
  },
  Intl,
  console,
};
sandbox.window = sandbox;
vm.createContext(sandbox);

vm.runInContext(fs.readFileSync(path.join(ROOT, 'i18n.js'), 'utf8'), sandbox);

const files = fs.readdirSync(path.join(ROOT, 'locales')).filter(f => f.endsWith('.js'));
let failures = 0;

for (const f of files) {
  try {
    vm.runInContext(fs.readFileSync(path.join(ROOT, 'locales', f), 'utf8'), sandbox);
  } catch (e) {
    console.log(`FAIL parse ${f}: ${e.message}`);
    failures++;
  }
}

// I18n 是 const 词法绑定，不是 sandbox 的属性 —— 校验逻辑必须在上下文内执行
const CHECK = `
(async () => {
  const out = [];
  let bad = 0;
  const el = document.documentElement;
  for (const [code, key] of [['en','checkout.submit'], ['zh-CN','checkout.submit'],
                             ['ja','orders.title'], ['ar','cart.checkout'],
                             ['de','catalog.buy']]) {
    await I18n.setLocale(code);
    const val = I18n.t(key);
    const lang = el.getAttribute('lang'), dir = el.getAttribute('dir');
    if (!val || val === key) { out.push('FAIL lookup ' + code + '/' + key); bad++; }
    if (lang !== code) { out.push('FAIL lang ' + code + ' -> ' + lang); bad++; }
    const wantDir = code === 'ar' ? 'rtl' : 'ltr';
    if (dir !== wantDir) { out.push('FAIL dir ' + code + ' -> ' + dir); bad++; }
    out.push(code.padEnd(6) + ' lang=' + lang + ' dir=' + dir + '  ' + key + ' = ' + val);
  }

  await I18n.setLocale('zh-CN');
  const interp = I18n.t('cart.added', {name: '马克杯'});
  if (interp.includes('{name}') || !interp.includes('马克杯')) {
    out.push('FAIL interpolation: ' + interp); bad++;
  }
  out.push('interp: ' + interp);

  await I18n.setLocale('de');
  const deMoney = I18n.money(129900, 'EUR'), deCountry = I18n.country('US');
  await I18n.setLocale('ja');
  const jaCountry = I18n.country('US');
  out.push('de money=' + deMoney + ' country(US)=' + deCountry);
  out.push('ja country(US)=' + jaCountry);
  if (deCountry === jaCountry) { out.push('FAIL country not localized'); bad++; }
  if (!deMoney.includes('€')) { out.push('FAIL currency symbol'); bad++; }

  await I18n.setLocale('xx-YY');
  if (I18n.locale() !== 'en') { out.push('FAIL unknown-locale fallback'); bad++; }
  if (I18n.t('no.such.key') !== 'no.such.key') {
    out.push('FAIL missing-key fallback'); bad++;
  }
  return {out, bad};
})()
`;

vm.runInContext(CHECK, sandbox).then(({out, bad}) => {
  out.forEach(line => console.log(line));
  failures += bad;
  console.log(`\nlocales loaded: ${files.length}`);
  console.log(failures ? `FAILURES: ${failures}` : 'ALL RUNTIME CHECKS PASSED');
  process.exit(failures ? 1 : 0);
});
