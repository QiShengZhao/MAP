#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SHOP_BASE_URL="${SHOP_BASE_URL:-}"

if [[ -n "${PYTHON:-}" ]]; then
  PYTHON_BIN="$PYTHON"
elif [[ -x "$ROOT_DIR/.venv-test/bin/python" ]]; then
  PYTHON_BIN="$ROOT_DIR/.venv-test/bin/python"
else
  PYTHON_BIN="python3"
fi
CURL=(curl --fail --silent --show-error
  --connect-timeout "${SHOP_CONNECT_TIMEOUT_SECONDS:-5}"
  --max-time "${SHOP_REQUEST_TIMEOUT_SECONDS:-30}"
  --retry "${SHOP_CURL_RETRIES:-2}" --retry-all-errors)

cd "$ROOT_DIR"

fail() {
  echo "shop release gate: $*" >&2
  exit 1
}

require_value() {
  local name="$1"
  [[ "${!name:-}" =~ [^[:space:]] ]] || fail "$name is required"
}

# A release gate without a target or payment credentials is only a build gate.
# It must never be possible to publish with the live smoke checks silently
# skipped (the previous script did exactly that when SHOP_BASE_URL was empty).
require_value SHOP_BASE_URL
require_value STRIPE_SHOP_KEY
require_value STRIPE_SHOP_WEBHOOK_SECRET
# The order service readiness probe requires a complete, secret-backed
# transactional mail configuration in production.  Keep this validation
# secret-free: only presence/shape is checked and no value is printed.
require_value COMMERCE_SMTP_HOST
require_value COMMERCE_SMTP_FROM
require_value COMMERCE_PLATFORM_ADMIN_EMAILS
smtp_port="${COMMERCE_SMTP_PORT:-465}"
[[ "$smtp_port" == "465" || "$smtp_port" == "587" ]] || \
  fail "COMMERCE_SMTP_PORT must be 465 or 587"
if [[ -n "${COMMERCE_SMTP_USER:-}" && -z "${COMMERCE_SMTP_PASSWORD:-}" ]]; then
  fail "COMMERCE_SMTP_PASSWORD is required when COMMERCE_SMTP_USER is set"
fi
if [[ -n "${COMMERCE_SMTP_PASSWORD:-}" && -z "${COMMERCE_SMTP_USER:-}" ]]; then
  fail "COMMERCE_SMTP_USER is required when COMMERCE_SMTP_PASSWORD is set"
fi
"$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' || \
  fail "Python 3.10+ is required (selected: $PYTHON_BIN)"
if [[ "$SHOP_BASE_URL" == https://* ]]; then
  require_value SHOP_PUBLIC_URL
  [[ "$SHOP_PUBLIC_URL" == https://* ]] || \
    fail "SHOP_PUBLIC_URL must use HTTPS for a production target"
  if [[ "$SHOP_PUBLIC_URL" =~ ^https://(localhost|127\.0\.0\.1|\[::1\])([:/]|$) ]]; then
    fail "SHOP_PUBLIC_URL must not point to localhost for a production target"
  fi
fi
require_value YUNEXPRESS_APP_ID
require_value YUNEXPRESS_APP_SECRET
require_value YUNEXPRESS_SOURCE_KEY
require_value YUNEXPRESS_API_BASE
require_value COMMERCE_DELIVERY_E2E_MODE
require_value COMMERCE_DELIVERY_E2E_EVIDENCE
[[ "${VITE_USE_MOCK:-0}" == "0" ]] || fail "VITE_USE_MOCK must be 0 for a release build"
[[ -f "$COMMERCE_DELIVERY_E2E_EVIDENCE" ]] || \
  fail "COMMERCE_DELIVERY_E2E_EVIDENCE must name an existing evidence file"

docker compose config --quiet
"$PYTHON_BIN" -m MAPstore.scripts.commerce_migration_baselines --check
"$PYTHON_BIN" -m pytest -c thor/pytest.ini -o addopts='' -q \
  integration/legacy/backend_tests/test_mapstore_boundary.py \
  integration/legacy/backend_tests/test_shop_deployment_contract.py \
  integration/legacy/backend_tests/test_platform_commerce_contract.py \
  integration/legacy/backend_tests/test_payment_channels.py \
  integration/legacy/backend_tests/test_payment_routing.py \
  integration/legacy/backend_tests/test_shop_discovery_contract.py \
  integration/legacy/backend_tests/test_t12_strict_quote_gate.py \
  integration/legacy/backend_tests/test_t12_quote_snapshot_contract.py \
  integration/legacy/backend_tests/test_shop_checkout_snapshot_contract.py \
  integration/legacy/backend_tests/test_refund_money_safety.py \
  integration/legacy/backend_tests/test_storefront_publishing.py \
  integration/legacy/backend_tests/test_shop_release_gate.py

if [[ "${SKIP_WEBFRONT_BUILD:-0}" != "1" ]]; then
  npm --prefix thor/webfront install --ignore-scripts
  npm --prefix MAPstore/webfront ci --ignore-scripts
  npm --prefix thor/webfront run typecheck
  npm --prefix MAPstore/webfront run verify:development -- --scope unit
  npm --prefix MAPstore/webfront run typecheck
  npm --prefix MAPstore/webfront run build
fi

# A green unit/build gate is not evidence that Stripe callbacks and a carrier
# actually completed the same order.  Validate the immutable bundle captured
# by the authorized end-to-end runner; this also proves the selected
# YunExpress service product is bound and covers that exact destination.
"$PYTHON_BIN" MAPstore/scripts/verify_commerce_delivery_e2e.py \
  "$COMMERCE_DELIVERY_E2E_EVIDENCE"

base="${SHOP_BASE_URL%/}"
"${CURL[@]}" "$base/healthz" >/dev/null
if ! "${CURL[@]}" "$base/readyz" >/dev/null; then
  # The probe body is intentionally not printed: readiness only exposes
  # non-sensitive reason codes.  Name the SMTP gate explicitly so a remote
  # secret-wiring failure cannot look like a generic smoke-test skip.
  fail "public readyz failed (dependencies or smtp_configuration release blocker)"
fi
store_html="$("${CURL[@]}" "$base/store/")"
"$PYTHON_BIN" MAPstore/scripts/verify_shop_discovery_contract.py \
  --base-url "$base" --timeout "${SHOP_REQUEST_TIMEOUT_SECONDS:-30}"
grep -q 'id="root"' <<<"$store_html" || \
  fail "shopfront did not return the application root"
if grep -Eqi 'prepaid (tax|taxes|duty|duties)|预付税费|预付关税' \
    <<<"$store_html"; then
  fail "shopfront metadata contains unsupported shipping/tax claims"
fi
if grep -Eqi '(^|[^0-9])(190\+|220\+)|worldwide (shipping|delivery)|全球.*(190\+|220\+)' \
    <<<"$store_html"; then
  fail "shopfront metadata contains unsupported destination-scope claims"
fi
products="$("${CURL[@]}" \
  "$base/v1/shop/products?page=1&page_size=50")"
categories="$("${CURL[@]}" "$base/v1/shop/categories")"
zones="$("${CURL[@]}" "$base/v1/shop/zones")"
CATEGORIES_JSON="$categories" "$PYTHON_BIN" - <<'PY'
import json
import os

try:
    categories = json.loads(os.environ["CATEGORIES_JSON"])
except (KeyError, TypeError, ValueError) as exc:
    raise SystemExit(f"CATEGORIES_JSON is not valid JSON: {exc}")
if not isinstance(categories, (dict, list)):
    raise SystemExit("CATEGORIES_JSON is not a JSON object/list")
PY

# Select an actually sellable product and a country from the configured
# shipping zones.  Empty zones, zones without countries, and an empty catalog
# are all hard failures because the checkout path cannot be exercised safely.
read -r product_id variant_id country currency < <(
PRODUCTS_JSON="$products" ZONES_JSON="$zones" "$PYTHON_BIN" - <<'PY'
import json
import os

def obj(name):
    try:
        value = json.loads(os.environ[name])
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(f"{name} is not valid JSON: {exc}")
    if not isinstance(value, dict):
        raise SystemExit(f"{name} must be a JSON object")
    return value

products = obj("PRODUCTS_JSON")
zones = obj("ZONES_JSON")
rows = products.get("products")
zone_rows = zones.get("zones")
if not isinstance(rows, list):
    raise SystemExit("products.products must be a JSON array")
if not isinstance(zone_rows, list) or not zone_rows:
    raise SystemExit("shipping zones are empty")

countries = []
for zone in zone_rows:
    if not isinstance(zone, dict):
        raise SystemExit("shipping zone entry is not an object")
    zone_countries = zone.get("countries")
    if not isinstance(zone_countries, list) or not zone_countries:
        raise SystemExit("shipping zone has no countries")
    normalized = [str(item).strip().upper() for item in zone_countries
                  if str(item).strip()]
    if any(len(item) != 2 or not item.isalpha() for item in normalized):
        raise SystemExit("shipping zone contains invalid ISO alpha-2 country code")
    countries.extend(normalized)
if not countries:
    raise SystemExit("shipping zones contain no countries")
unique_countries = sorted(set(countries))
if len(countries) != len(unique_countries):
    raise SystemExit("shipping zones contain overlapping country assignments")
product = None
variant_id = "-"
for row in rows:
    if (not isinstance(row, dict) or not row.get("id")
            or not bool(row.get("in_stock"))
            or int(row.get("stock") or 0) <= 0):
        continue
    variants = row.get("variants")
    if isinstance(variants, list) and variants:
        variant = next((item for item in variants
                        if isinstance(item, dict) and item.get("id")
                        and bool(item.get("in_stock"))
                        and int(item.get("stock") or 0) > 0), None)
        if variant is None:
            continue
        variant_id = str(variant["id"])
    product = row
    break
if product is None:
    raise SystemExit("no in-stock product is available for checkout smoke")
print(str(product["id"]), variant_id, "US",
      str(product.get("currency") or "USD"))
PY
)

check_quote() {
  local quote_country="$1"
  local quote_args=(--get "$base/v1/shop/quote"
    --data-urlencode "country=$quote_country"
    --data-urlencode "product_id=$product_id"
    --data-urlencode "qty=1")
  if [[ "$variant_id" != "-" ]]; then
    quote_args+=(--data-urlencode "variant_id=$variant_id")
  fi
  local quote
  quote="$("${CURL[@]}" "${quote_args[@]}")"
  PRODUCTS_JSON="$products" ZONES_JSON="$zones" QUOTE_JSON="$quote" \
    QUOTE_COUNTRY="$quote_country" "$PYTHON_BIN" - <<'PY'
import json
import os

for name in ("PRODUCTS_JSON", "ZONES_JSON", "QUOTE_JSON"):
    try:
        value = json.loads(os.environ[name])
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(f"{name} is not valid JSON: {exc}")
    if not isinstance(value, dict):
        raise SystemExit(f"{name} must be a JSON object")

quote = json.loads(os.environ["QUOTE_JSON"])
if not isinstance(quote.get("zone"), str) or not quote["zone"].strip():
    raise SystemExit("shipping quote did not resolve a zone")
if quote.get("service_level") != "tracked_standard":
    raise SystemExit(f"{os.environ['QUOTE_COUNTRY']} quote is not tracked_standard")
for key in ("subtotal_cents", "shipping_fee_cents", "total_cents"):
    value = quote.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise SystemExit(f"shipping quote has invalid {key}")
if quote["total_cents"] < quote["subtotal_cents"] + quote["shipping_fee_cents"]:
    raise SystemExit("shipping quote total is below subtotal plus shipping")
tax = quote.get("tax")
if not isinstance(tax, dict):
    raise SystemExit("shipping quote has no tax contract")
if tax.get("incoterm") != "DDU" or tax.get("collected") is not False:
    raise SystemExit(
        f"{os.environ['QUOTE_COUNTRY']} quote must be DDU and must not collect tax")
due = tax.get("due_on_delivery_cents")
if isinstance(due, bool) or not isinstance(due, (int, float)) or due < 0:
    raise SystemExit("launch quote has invalid due_on_delivery_cents")
eta_min = quote.get("eta_min_business_days")
eta_max = quote.get("eta_max_business_days")
if (isinstance(eta_min, bool) or isinstance(eta_max, bool)
        or not isinstance(eta_min, (int, float))
        or not isinstance(eta_max, (int, float))
        or eta_min <= 0 or eta_max < eta_min or eta_max > 35):
    raise SystemExit(f"{os.environ['QUOTE_COUNTRY']} quote has invalid delivery SLA")
PY
}

# Exercise approved launch markets across North America, Europe, Asia,
# Oceania, South America, Africa, and the Middle East. Language coverage is
# verified separately and never used as a proxy for shipping eligibility.
# Static zone entries are only merchant intent, not proof of carrier service.
# The evidence validator above verifies one real provider-bound destination.
# Quote/payment smoke every configured zone country without claiming all of
# them can be released merely because they are present in local data.
mapfile -t LAUNCH_SMOKE_COUNTRIES < <(
  ZONES_JSON="$zones" "$PYTHON_BIN" - <<'PY'
import json, os
zones = json.loads(os.environ["ZONES_JSON"])
print("\n".join(sorted({str(code).strip().upper()
    for zone in zones.get("zones", []) if isinstance(zone, dict)
    for code in zone.get("countries", []) if str(code).strip()})))
PY
)
for launch_country in "${LAUNCH_SMOKE_COUNTRIES[@]}"; do
  check_quote "$launch_country"
done

# The displayed methods must come from the same PaymentChannel selector used
# by order creation.  A successful provider ping is insufficient when the
# country/currency projection is empty (the split-service bug that previously
# made Stripe usable in the backend but invisible at checkout).
for launch_country in "${LAUNCH_SMOKE_COUNTRIES[@]}"; do
  payment_methods="$("${CURL[@]}" --get "$base/v1/shop/payment-methods" \
    --data-urlencode "country=$launch_country" \
    --data-urlencode "currency=$currency")"
  PAYMENT_METHODS_JSON="$payment_methods" PAYMENT_COUNTRY="$launch_country" \
    PAYMENT_CURRENCY="$currency" \
    "$PYTHON_BIN" - <<'PY'
import json
import os

try:
    payload = json.loads(os.environ["PAYMENT_METHODS_JSON"])
except (KeyError, TypeError, ValueError) as exc:
    raise SystemExit(f"PAYMENT_METHODS_JSON is not valid JSON: {exc}")
methods = payload.get("methods") if isinstance(payload, dict) else None
if not isinstance(methods, list):
    raise SystemExit("payment methods response has no methods array")
online = [row for row in methods
          if isinstance(row, dict) and row.get("kind") == "online"
          and row.get("cod") is False and str(row.get("code") or "").strip()]
if not online:
    raise SystemExit(
        f"no online non-COD payment method for {os.environ['PAYMENT_COUNTRY']}/{os.environ['PAYMENT_CURRENCY']}")
PY
done

echo "shop release gate passed"
