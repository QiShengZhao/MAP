const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, 'ui.tsx'), 'utf8');
const styles = fs.readFileSync(path.join(__dirname, '../styles/product-card.css'), 'utf8');

test('product cards protect long titles and mixed-direction content', () => {
  assert.match(source, /<article dir="auto" className="marketplace-product-card/);
  assert.match(source, /<div className="product-card-body">/);
  const body = styles.match(/\.marketplace-product-card > div\.product-card-body\s*\{([^}]+)\}/)?.[1] ?? '';
  for (const rule of ['display: flex', 'flex: 1', 'flex-direction: column', 'min-width: 0', 'overflow-wrap: anywhere']) {
    assert.ok(body.includes(rule), `Missing product body rule: ${rule}`);
  }
  assert.match(source, /<h3 dir="auto" className="line-clamp-2 min-w-0 break-words">/);
  assert.match(source, /<bdi>\{p\.seller\.store_name\}<\/bdi>/);
  assert.match(styles, /\.product-card-seller bdi\s*\{[^}]*text-overflow:\s*ellipsis/);
});

test('product cards use translated titles and image placeholders', () => {
  assert.match(source, /const name = p\.name\?\.trim\(\) \|\| t\("product.details"\)/);
  assert.match(source, /<Img [^>]*alt=\{name\} fallback="card"/);
  assert.match(source, /t\(src \? "product.imageError" : "product.imageUnavailable"\)/);
  assert.match(source, /<span>\{unavailable\}<\/span>/);
});
