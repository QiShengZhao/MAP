"""#29：商城首屏响应式 —— CSS 断点齐全、窄视口无横向溢出。"""
import re
from pathlib import Path

CSS = Path("app/static/css/shopfront.css")
HTML = Path("app/static/shopfront/index.html")


def test_shopfront_css_has_responsive_breakpoints():
    css = CSS.read_text(encoding="utf-8")
    medias = re.findall(r"@media[^{]+\{", css)
    assert len(medias) >= 3, f"media_queries too few: {len(medias)}"
    # 统一标尺（#37）：平板 1024 / 手机 640 两级，CSS 与 HTML critical-mq 同源
    joined = " ".join(medias)
    assert "640px" in joined
    assert "1024px" in joined
    assert "overflow-x:hidden" in css.replace(" ", "")


def test_shopfront_html_declares_viewport_and_critical_mq():
    html = HTML.read_text(encoding="utf-8")
    assert 'name="viewport"' in html
    assert "width=device-width" in html
    # 审计工具只扫 HTML 时也能看到断点（外链 CSS 之外补一条关键）
    assert "@media" in html
