"""#14/#15：商城首屏信任背书、B2C 优惠券挽留、图片 a11y/性能属性。

视觉审计报告的 P1：Hero 无支付信任要素、B2B 询盘表单错配遮挡主内容；
全站 <img> 无 alt / lazy / 尺寸声明导致 load≈6s 与 CLS 风险。
"""
import re
from pathlib import Path

SHOPFRONT = Path("app/static/shopfront/index.html")
I18N = Path("app/static/js/i18n.js")


def _html() -> str:
    return SHOPFRONT.read_text(encoding="utf-8")


def _imgs(html: str) -> list[str]:
    return re.findall(r"<img\b[^>]*>", html, flags=re.I)


def test_hero_exposes_payment_trust_badges():
    """主 CTA 下方必须有支付信任区（Visa/MC/Amex/Stripe + 安全/退换文案）。"""
    html = _html()
    assert 'id="sfTrust"' in html or 'class="sf-trust"' in html
    lowered = html.lower()
    for mark in ("visa", "mastercard", "amex", "stripe"):
        assert mark in lowered, f"首屏缺少支付徽标：{mark}"
    # 文案走 i18n，不能只写死英文
    assert "trust.secure" in html and "trust.returns" in html


def test_no_b2b_inquiry_company_field():
    """B2B 询盘（公司名称/留言）不得再遮挡首屏；改为邮箱换券。"""
    html = _html()
    assert "inqCompany" not in html
    assert "inquiry.company" not in html
    assert "Get a Free Quote" not in html
    assert "免费获取报价" not in html
    # 优惠券挽留表单仍在
    assert 'id="sfInquiry"' in html
    assert "inquiry.title" in html
    # Header CTA 不再是 B2B 报价话术
    en = I18N.read_text(encoding="utf-8")
    m = re.search(r"'hero\.quote':\s*'([^']*)'", en)
    assert m, "缺少 hero.quote"
    assert "quote" not in m.group(1).lower()
    assert "询价" not in m.group(1)


def test_coupon_form_is_email_capture_only():
    """邮箱换券：只要邮箱（+提交），不要公司/长留言。"""
    html = _html()
    form = html.split('id="sfInquiry"', 1)[1].split("</form>", 1)[0]
    assert 'id="inqEmail"' in form
    assert "textarea" not in form.lower()
    assert "inqCompany" not in form
    assert "inqMsg" not in form


def test_all_images_have_alt_lazy_and_size():
    """#15：每张图都有非空 alt；首屏外 lazy；声明宽高消除 CLS。"""
    imgs = _imgs(_html())
    assert len(imgs) >= 10, f"img 数量异常：{len(imgs)}"
    missing_alt = []
    missing_size = []
    below_fold_no_lazy = []
    for i, tag in enumerate(imgs):
        alt_m = re.search(r'\balt="([^"]*)"', tag)
        if not alt_m or not alt_m.group(1).strip():
            # data-product-image 由 JS 填 alt；静态占位允许用空串，但必须有属性
            # 审计要求 no_alt=0：占位也要有描述性 fallback
            if 'data-product-image' in tag:
                if not alt_m or alt_m.group(1) == "":
                    missing_alt.append((i, tag[:80]))
            else:
                missing_alt.append((i, tag[:80]))
        if not re.search(r'\bwidth="\d+"', tag) or not re.search(r'\bheight="\d+"', tag):
            missing_size.append((i, tag[:80]))
        # logo 在首屏，可不 lazy；其余应 lazy
        if 'logo-theme' not in tag and 'loading="lazy"' not in tag:
            below_fold_no_lazy.append((i, tag[:80]))
    assert not missing_alt, f"缺少非空 alt：{missing_alt[:5]}"
    assert not missing_size, f"缺少 width/height：{missing_size[:5]}"
    assert not below_fold_no_lazy, f"首屏外未懒加载：{below_fold_no_lazy[:5]}"


def test_coupon_and_trust_keys_in_english_dictionary():
    src = I18N.read_text(encoding="utf-8")
    for key in (
        "hero.quote",
        "inquiry.title",
        "inquiry.hint",
        "inquiry.submit",
        "inquiry.sent",
        "inquiry.email",
        "inquiry.emailPh",
        "inquiry.codeHint",
        "trust.secure",
        "trust.returns",
        "trust.payments",
    ):
        assert f"'{key}':" in src, f"英文基准缺少 {key}"
    for gone in (
        "inquiry.company",
        "inquiry.companyPh",
        "inquiry.message",
        "inquiry.messagePh",
        "inquiry.name",
        "inquiry.namePh",
    ):
        assert f"'{gone}':" not in src, f"B2B 询盘词条应已移除：{gone}"
