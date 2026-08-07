"""#37：响应式断点统一为 640 / 768 / 1024。"""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"


def test_breakpoint_variety_is_standardized():
    texts = []
    for path in STATIC.rglob("*"):
        if path.suffix.lower() not in {".css", ".html"}:
            continue
        texts.append(path.read_text(encoding="utf-8", errors="ignore"))
    blob = "\n".join(texts)
    widths = sorted({int(m) for m in re.findall(
        r"@media[^{]*max-width:\s*(\d+)px", blob)})
    # 只允许设计标尺三档（允许子集）
    allowed = {640, 768, 1024}
    assert widths, "no media breakpoints found"
    assert set(widths) <= allowed, f"non-standard breakpoints: {widths}"
    assert len(widths) <= 4
