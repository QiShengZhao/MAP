"""商城国际化与国家→语言映射完整性检查。"""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "workbuddy"))

from wb_admin import COUNTRY_TO_LANG, missing_lang_hint  # noqa: E402

I18N = Path("app/static/js/i18n.js")
LOCALES_DIR = Path("app/static/js/locales")
KEY_RE = re.compile(r"^\s*'([\w.]+)':\s*'(.*)',?\s*$")
KEY_RE_DQ = re.compile(r"^\s*'([\w.]+)':\s*\"(.*)\",?\s*$")
PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


def _parse_dict(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        m = KEY_RE.match(line) or KEY_RE_DQ.match(line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def _english() -> dict:
    src = I18N.read_text(encoding="utf-8")
    start = src.index("const EN = {")
    end = src.index("\n  };", start)
    return _parse_dict(src[start:end])


def _locale_files():
    return sorted(LOCALES_DIR.glob("*.js"))

# 公开商城本地化语种全集（SKILL.md 声明的 19 语种）
LOCALES = {"en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt",
           "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id",
           "hi"}


def test_mapping_covers_all_platform_locales():
    missing = LOCALES - set(COUNTRY_TO_LANG.values())
    assert not missing, f"缺少国家映射的语种: {sorted(missing)}"


def test_typical_country_lang_pairs():
    assert COUNTRY_TO_LANG["JP"] == "ja"
    assert COUNTRY_TO_LANG["KR"] == "ko"
    assert COUNTRY_TO_LANG["FR"] == "fr"
    assert COUNTRY_TO_LANG["DE"] == "de"
    assert COUNTRY_TO_LANG["US"] == "en"
    assert COUNTRY_TO_LANG["CN"] == "zh-CN"
    assert COUNTRY_TO_LANG["TW"] == "zh-TW"
    assert COUNTRY_TO_LANG["SA"] == "ar"   # 沙特阿拉伯 → 阿拉伯语
    assert COUNTRY_TO_LANG["AR"] == "es"   # 阿根廷 → 西班牙语（勿与 ar 混淆）
    assert COUNTRY_TO_LANG["BR"] == "pt"
    assert COUNTRY_TO_LANG["IN"] == "hi"


def test_missing_lang_hint_empty_without_countries():
    assert missing_lang_hint([], {"ja": "…"}, {}) == ""
    assert missing_lang_hint(None, {}, {}) == ""


def test_missing_lang_hint_empty_when_covered():
    names = {"ja": "充電器", "fr": "Chargeur"}
    descs = {"ja": "説明"}
    assert missing_lang_hint(["JP", "FR"], names, descs) == ""
    # 国家大小写不敏感；任一字段覆盖该语种即算覆盖
    assert missing_lang_hint(["jp", "fR"], names, descs) == ""


def test_missing_lang_hint_reports_missing_locale():
    hint = missing_lang_hint(["JP", "FR", "DE"], {"ja": "…"}, {})
    assert "fr" in hint and "de" in hint and "ja" not in hint


def test_missing_lang_hint_ignores_unknown_countries():
    assert missing_lang_hint(["XX", "ZZ"], {}, {}) == ""

@pytest.mark.parametrize("path", _locale_files(), ids=lambda p: p.stem)
def test_locale_matches_english_keys(path):
    en = _english()
    loc = _parse_dict(path.read_text(encoding="utf-8"))
    missing = set(en) - set(loc)
    extra = set(loc) - set(en)
    assert not missing, f"{path.stem} 缺少词条：{sorted(missing)[:10]}"
    assert not extra, f"{path.stem} 多出词条：{sorted(extra)[:10]}"


@pytest.mark.parametrize("path", _locale_files(), ids=lambda p: p.stem)
def test_locale_preserves_placeholders(path):
    """占位符是渲染契约：翻译掉 {amount} 会让用户看到字面花括号。"""
    en = _english()
    loc = _parse_dict(path.read_text(encoding="utf-8"))
    for key, en_val in en.items():
        if key not in loc:
            continue
        want = set(PLACEHOLDER_RE.findall(en_val))
        got = set(PLACEHOLDER_RE.findall(loc[key]))
        assert want == got, (
            f"{path.stem} 的 {key} 占位符不一致：期望 {sorted(want)}，"
            f"实际 {sorted(got)}")


@pytest.mark.parametrize("path", _locale_files(), ids=lambda p: p.stem)
def test_locale_registers_matching_code(path):
    """文件名即语种码，注册码必须一致，否则永远命中不到。"""
    src = path.read_text(encoding="utf-8")
    m = re.search(r"I18n\.register\('([\w-]+)'", src)
    assert m, f"{path.stem} 未调用 I18n.register"
    assert m.group(1) == path.stem, (
        f"{path.name} 注册码为 {m.group(1)}，与文件名不符")


def test_brand_name_kept_untranslated():
    for path in _locale_files():
        loc = _parse_dict(path.read_text(encoding="utf-8"))
        assert loc.get("brand.name") == "MAP Shop", (
            f"{path.stem} 改动了品牌名")


def test_shop_js_uses_i18n_for_new_features():
    """新增的 SKU / 分类 / 评价 / 访客 / RMA 前端必须走取词，不能硬编码中文。"""
    src = Path("app/static/js/shop.js").read_text(encoding="utf-8")
    for key in ["variant.pick", "variant.required", "catalog.allCategories",
                "catalog.priceFrom", "review.write", "review.submitted",
                "guest.email", "guest.lookup", "rma.request", "rma.shipBack",
                "support.title", "support.newTicket", "support.reply",
                "support.guestLookup", "support.closedHint"]:
        assert f"'{key}'" in src, f"shop.js 未使用词条 {key}"


def test_rma_status_labels_cover_every_backend_state():
    """后端状态机的每个状态都要有对应词条，否则 badge 会显示裸英文。"""
    from app.platform_services.shop_rma import TRANSITIONS
    en = _english()
    for status in TRANSITIONS:
        assert f"rma.status.{status}" in en, f"缺少 rma.status.{status}"


def test_support_status_labels_cover_every_backend_state():
    """工单状态机的每个状态都要有词条，否则 badge 会显示裸英文。"""
    from services.shop_support.support_flow import ALL_STATUSES, PRIORITIES
    en = _english()
    for status in ALL_STATUSES:
        assert f"support.status.{status}" in en, f"缺少 support.status.{status}"
    for p in PRIORITIES:
        assert f"support.priority.{p}" in en, f"缺少 support.priority.{p}"


def test_order_statuses_have_labels():
    """订单状态词条从状态机派生，不再手抄清单。

    手抄清单挡不住漂移：B1-4 加了 partially_shipped / partially_refunded，
    原来那份写死的列表一声不吭照样绿，前台却会把裸英文枚举值显示给买家。
    """
    from services.shop_order.order_statemachine import ALLOWED
    en = _english()
    for status in ALLOWED:
        assert f"status.{status}" in en, f"缺少 status.{status}"


def test_shipment_statuses_have_labels():
    """物流轨迹状态来自承运商，不在订单状态机里，只能列举。"""
    en = _english()
    for s in ["in_transit", "out_for_delivery", "exception", "returned"]:
        assert f"status.{s}" in en, f"缺少 status.{s}"


# ---------------------------------------------------------------------------
# 译文原样照抄英文，键集测试是发现不了的：键在、占位符也在，页面照样渲染英文。
# 下面这道棘轮把「已知未译」显式登记成清单，新增词条只要没翻译就会红。

# top.support 是邮箱地址，19 个语种都保持原样——这是清单里唯一一条。
UNTRANSLATED_BACKLOG = frozenset({'top.support'})

# 同形词：这些语种的正确译法与英文逐字相同（Details / Status / RMA / Email /
# Support / Options），不是漏译，单独放行。
SAME_AS_ENGLISH_OK = {
    'de': {'about.emergency', 'catalog.details', 'common.optional',
           'detail.status', 'orders.status', 'support.agent',
           'support.priority.normal', 'support.title'},
    'es': {'inquiry.email', 'support.priority.normal'},
    'fr': {'orders.actions', 'support.message',
           'support.messages', 'variant.pick'},
    'hi': {'rma.rmaNo'},
    'id': {'auth.email', 'cart.checkout', 'checkout.title', 'detail.status',
           'inquiry.email', 'orders.status', 'review.rating',
           'support.priority.normal'},
    'it': {'auth.password', 'inquiry.email', 'nav.home'},
    'ja': {'hero.quote'},
    'nl': {'about.emergency', 'catalog.details', 'detail.status',
           'detail.tracking', 'nav.home', 'orders.detail', 'orders.status',
           'support.agent', 'support.priority.urgent', 'support.title'},
    'pl': {'detail.status', 'orders.status', 'rma.rmaNo'},
    'pt': {'hero.quote', 'support.priority.normal'},
    'ru': {'inquiry.email', 'rma.rmaNo'},
    'sv': {'detail.status', 'orders.status', 'rma.rmaNo', 'support.agent',
           'support.priority.normal', 'support.title'},
    'tr': {'rma.rmaNo', 'support.priority.normal'},
    'vi': {'auth.email', 'inquiry.email'},
}


@pytest.mark.parametrize("path", _locale_files(), ids=lambda p: p.stem)
def test_locale_values_are_actually_translated(path):
    """新增词条必须真翻译；要留英文就得显式登记，不能悄悄混过去。"""
    en = _english()
    loc = _parse_dict(path.read_text(encoding="utf-8"))
    same = {k for k, v in loc.items()
            if k != "brand.name" and en.get(k) == v}
    unexpected = same - UNTRANSLATED_BACKLOG - SAME_AS_ENGLISH_OK.get(
        path.stem, set())
    assert not unexpected, (
        f"{path.stem} 有 {len(unexpected)} 个词条原样照抄英文："
        f"{sorted(unexpected)[:10]}；确实无需翻译请登记到 SAME_AS_ENGLISH_OK")


def test_backlog_entries_still_exist():
    """积压清单会随词条改名而腐烂，这里保证它指向的键都还在。"""
    en = _english()
    stale = sorted(UNTRANSLATED_BACKLOG - set(en))
    assert not stale, f"积压清单里的词条已不存在，请清理：{stale}"
