"""MAPstore 商城国际化契约。

商城前台已经是 ``MAPstore/webfront`` 下的 React 应用；这里直接检查它的
TypeScript 字典和 provider，避免测试重新依赖已删除的 workbuddy 或旧版
``thor/platform/static/js`` 商城。
"""

import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
SHOP_SRC = ROOT / "MAPstore/webfront/apps/shopfront/src"
I18N_ROOT = SHOP_SRC / "i18n"
INDEX = I18N_ROOT / "index.tsx"
MARKETS = I18N_ROOT / "markets.ts"
DICT_RE = re.compile(
    r'^\s*"([^\"]+)":\s*([\'\"])(.*)\2,?\s*(?://.*)?$')
PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")

# LANGS 是前台公开的语言选择器契约。ms/he 目前明确回退英文，仍须在
# provider 中注册，否则浏览器语言探测会把用户静默降级到不受支持的语言。
EXPECTED_LANGS = {
    "en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it",
    "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he",
}


def _parse_dict(path: Path) -> dict[str, str]:
    """Parse the deliberately simple ``Record<string, string>`` source files."""
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = DICT_RE.match(line)
        if match:
            out[match.group(1)] = match.group(3)
    return out


def _english() -> dict[str, str]:
    return _parse_dict(I18N_ROOT / "en.ts")


def _locale_files() -> list[Path]:
    return sorted(path for path in I18N_ROOT.glob("*.ts")
                  if path.stem in EXPECTED_LANGS)


def test_provider_registers_every_dictionary_and_supported_language():
    src = INDEX.read_text(encoding="utf-8")
    registered = set(re.findall(r'\{ code: "([\w-]+)", name:', src))
    assert registered == EXPECTED_LANGS
    for code in EXPECTED_LANGS:
        assert (I18N_ROOT / f"{code}.ts").is_file(), code


def test_storefront_market_directory_matches_release_gate_and_checkout_is_controlled():
    markets = MARKETS.read_text(encoding="utf-8")
    registered = set(re.findall(r'code: "([A-Z]{2})", name:', markets))
    assert registered == {
        "US", "CA", "GB", "CN", "TW", "HK", "DE", "FR", "ES", "PT", "IT",
        "NL", "RU", "PL", "SE", "TR", "JP", "KR", "SG", "MY", "TH", "VN",
        "ID", "IN", "AU", "BR", "ZA", "AE", "IL",
    }
    language_codes = set(re.findall(r'languages: \[([^\]]+)\]', markets))
    mentioned_languages = set(re.findall(r'"([a-z]{2}(?:-[A-Z]{2})?)"', " ".join(language_codes)))
    assert EXPECTED_LANGS <= mentioned_languages
    assert "语言覆盖与可配送范围是两个独立事实" in markets
    checkout = (SHOP_SRC / "pages/shop.tsx").read_text(encoding="utf-8")
    assert "getShippingZones" in checkout
    assert '<select className="input" required autoComplete="country"' in checkout
    assert 'maxLength={2} autoComplete="country"' not in checkout


def test_provider_uses_mapstore_i18n_and_no_legacy_shop_assets():
    src = (SHOP_SRC / "App.tsx").read_text(encoding="utf-8")
    assert 'from "@/i18n"' in src
    assert "I18nProvider" in src
    assert not (ROOT / "thor/platform/static/js/shop.js").exists()
    assert not (ROOT / "thor/platform/static/js/i18n.js").exists()
    assert not (ROOT / "thor/platform/static/js/locales").exists()


def test_locale_keys_only_fall_back_to_english():
    """翻译可缺省（provider 会回退），但不能制造前台永远不会读取的键。"""
    en = _english()
    assert en
    for path in _locale_files():
        extra = sorted(set(_parse_dict(path)) - set(en))
        assert not extra, f"{path.stem} 含英文基准不存在的词条：{extra[:10]}"


@pytest.mark.parametrize("path", _locale_files(), ids=lambda p: p.stem)
def test_locale_preserves_placeholders(path: Path):
    en = _english()
    loc = _parse_dict(path)
    for key, value in loc.items():
        want = set(PLACEHOLDER_RE.findall(en[key]))
        got = set(PLACEHOLDER_RE.findall(value))
        assert want == got, (
            f"{path.stem} 的 {key} 占位符不一致："
            f"期望 {sorted(want)}，实际 {sorted(got)}")


@pytest.mark.parametrize("path", _locale_files(), ids=lambda p: p.stem)
def test_brand_name_kept_untranslated(path: Path):
    assert _parse_dict(path).get("home.mq6") == "MAP Shop"


@pytest.mark.parametrize("path", _locale_files(), ids=lambda p: p.stem)
def test_hero_trust_has_no_unverified_order_volume_claim(path: Path):
    """首页信任条只能描述已验证能力，不能伪造累计订单量。"""
    value = _parse_dict(path).get("home.heroTrust", "").casefold()
    assert value
    forbidden = (
        "500 000", "500.000", "500,000", "500 mil",
        "50 万", "50 萬", "50万", "50만",
        " orders", "bestellungen", "commandes", "pedidos", "ordini",
        "bestellingen", "beställningar", "zamówień", "заказов",
        "sipariş", "订单", "訂單", "注文", "주문",
    )
    found = [claim for claim in forbidden if claim in value]
    assert not found, f"{path.stem} 的 home.heroTrust 含未验证订单量：{found}"


def test_shopfront_reads_copy_from_mapstore_dictionary():
    """页面必须消费新 provider 的键，而不是旧版静态 shop.js。"""
    source = (SHOP_SRC / "pages/shop.tsx").read_text(encoding="utf-8")
    assert "useI18n" in source
    for key in ("nav.shop", "product.addToCart", "cart.checkoutGroup",
                "checkout.placeOrder", "product.reviews"):
        assert f't("{key}"' in source


def test_backend_status_contracts_have_current_ui_labels():
    """状态机继续由后端驱动，但前台标签来自当前 MAPstore 字典。"""
    en = _english()
    required = {
        "common.empty", "common.outOfStock", "product.inStock",
        "product.reviews", "cart.title", "checkout.title",
    }
    assert required <= set(en)


def test_account_and_variant_copy_complete_in_every_supported_language():
    keys = {'auth.hero', 'auth.heroSub', 'auth.welcome', 'auth.signInHint', 'auth.registerHint',
            'auth.passwordHelp', 'auth.showPassword', 'auth.hidePassword', 'auth.help',
            'auth.terms', 'auth.working', 'auth.loginError', 'auth.error', 'auth.rateLimit',
            'auth.capsLock', 'product.optionEdition', 'product.optionStandard'}
    for path in _locale_files():
        assert keys <= set(_parse_dict(path)), path.stem
