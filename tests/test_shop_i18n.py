"""商城国际化词条完整性：所有语种必须与英文基准键集一致、占位符不丢。

词条由多人/多轮补充，最容易出的问题是漏键和占位符被翻译掉（运行时会渲染出
字面量 {amount} 或直接回落英文），这里在 CI 里挡住。
"""
import re
from pathlib import Path

import pytest

I18N = Path("app/static/js/i18n.js")
LOCALES_DIR = Path("app/static/js/locales")

KEY_RE = re.compile(r"^\s*'([\w.]+)':\s*'(.*)',?\s*$")
PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


def _parse_dict(text: str) -> dict:
    """从 JS 字典字面量里抽 key -> value（词条均为单引号单行）。"""
    out = {}
    for line in text.splitlines():
        m = KEY_RE.match(line)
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


def test_english_baseline_is_non_trivial():
    en = _english()
    assert len(en) > 100, f"英文基准词条过少：{len(en)}"
    assert "brand.name" in en and "checkout.submit" in en


def test_every_declared_locale_has_a_file():
    """i18n.js 里登记的语种必须都有词条文件，否则切过去会整页回落英文。"""
    src = I18N.read_text(encoding="utf-8")
    declared = set(re.findall(r"\{code: '([\w-]+)', name:", src))
    declared.discard("en")                       # 英文内置在 i18n.js
    have = {p.stem for p in _locale_files()}
    assert declared <= have, f"缺少词条文件：{sorted(declared - have)}"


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
                "guest.email", "guest.lookup", "rma.request", "rma.shipBack"]:
        assert f"'{key}'" in src, f"shop.js 未使用词条 {key}"


def test_rma_status_labels_cover_every_backend_state():
    """后端状态机的每个状态都要有对应词条，否则 badge 会显示裸英文。"""
    from app.platform_services.shop_rma import TRANSITIONS
    en = _english()
    for status in TRANSITIONS:
        assert f"rma.status.{status}" in en, f"缺少 rma.status.{status}"


def test_order_and_shipment_statuses_have_labels():
    en = _english()
    for s in ["pending_payment", "paid", "shipped", "delivered", "cancelled",
              "refunded", "in_transit", "out_for_delivery", "exception",
              "returned"]:
        assert f"status.{s}" in en, f"缺少 status.{s}"


def test_shopfront_loads_i18n_before_shop():
    """i18n.js 必须先于 shop.js 加载，否则 t() 未定义直接白屏。"""
    html = Path("app/static/shopfront/index.html").read_text(encoding="utf-8")
    assert html.index("/js/i18n.js") < html.index("/js/shop.js")
    assert 'lang="en"' in html, "门面默认语言应为英文（跨境站默认受众）"
