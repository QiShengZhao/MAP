"""Sync missing EN i18n keys into locale files (keeps CI key-parity)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
I18N = ROOT / "app/static/js/i18n.js"
LOCALES = ROOT / "app/static/js/locales"
KEY_RE = re.compile(r"^\s*'([\w.]+)':\s*'(.*)',?\s*$")

ZH_TW = {
    "brand.tagline": "跨境商城",
    "hero.eyebrow": "跨境零售體系",
    "hero.cta": "立即選購",
    "hero.ctaOrders": "查詢訂單",
    "top.support": "support@metaflowing.com",
    "about.eyebrow": "為什麼選擇 MAP Shop",
    "about.title": "值得信賴的全球配送",
    "about.body": "自營商品、運費透明試算、支援預付稅費（如適用），出貨後全程物流軌跡可查。",
    "about.point1": "自營選品，品質可控",
    "about.point2": "物流軌跡即時更新",
    "about.point3": "Stripe / Waffo 安全結算",
    "about.statLabel": "覆蓋配送分區",
    "about.hint": "按目的地分區報價，並結合重量計費。",
    "products.eyebrow": "商品展廳",
    "products.title": "精選商品",
    "products.subtitle": "瀏覽在售目錄 — 立即購買，或加入購物車合併運費下單。",
    "stats.regions": "配送分區",
    "stats.tracking": "即時追蹤",
    "stats.duty": "稅費預付選項",
    "stats.payment": "安全付款",
    "features.eyebrow": "我們提供",
    "features.title": "為跨境購物而生",
    "features.subtitle": "從瀏覽到簽收，一站完成，無需離開 MAP Shop。",
    "feature.ship.title": "全球運費分區",
    "feature.ship.body": "按目的地試算，含首件、加件與計重檔位。",
    "feature.track.title": "物流即時追蹤",
    "feature.track.body": "在訂單頁查看從出貨到妥投的承運商事件。",
    "feature.pay.title": "安全付款",
    "feature.pay.body": "實體商品走 Stripe Checkout，數位商品走 Waffo。",
    "feature.support.title": "買家服務",
    "feature.support.body": "退款申請、地址簿與訂單歷史集中管理。",
    "banner.title": "準備下單了嗎？",
    "banner.body": "選好商品、確認目的地，幾分鐘內完成結算。",
    "banner.cta": "瀏覽商品",
    "footer.explore": "探索",
    "footer.contact": "聯絡我們",
    "footer.blurb": "MAP Shop 是多智能體平台的自營跨境門店 — 實體商品、全球配送與安全結算。",
}


def parse_dict(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        m = KEY_RE.match(line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def english() -> dict:
    src = I18N.read_text(encoding="utf-8")
    start = src.index("const EN = {")
    end = src.index("\n  };", start)
    return parse_dict(src[start:end])


def main() -> None:
    en = english()
    for path in sorted(LOCALES.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        loc = parse_dict(text)
        missing = [k for k in en if k not in loc]
        if not missing:
            print(f"{path.stem}: ok")
            continue
        lines = text.splitlines(keepends=True)
        out = []
        inserted = False
        for line in lines:
            out.append(line)
            m = KEY_RE.match(line.rstrip("\n"))
            if not inserted and m and m.group(1) == "footer.language":
                for k in missing:
                    val = ZH_TW.get(k, en[k]) if path.stem == "zh-TW" else en[k]
                    out.append(f"  '{k}': '{val}',\n")
                inserted = True
        if not inserted:
            raise SystemExit(f"could not insert into {path}")
        path.write_text("".join(out), encoding="utf-8")
        print(f"{path.stem}: added {len(missing)}")


if __name__ == "__main__":
    main()
