"""Idempotently maintain the MAP Shop platform category taxonomy.

Run inside the API container with ``CATALOG_APPLY=1`` to create/update data.
Without that flag the script only reports the planned changes.
"""
from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request


# Amazon-style retail departments adapted to MAP Shop.  Visual themes belong
# to storefront presentation and must never determine this business taxonomy.
TAXONOMY: list[tuple[str, str, str, list[tuple[str, str, str]]]] = [
    ("electronics", "Electronics", "电子数码", [
        ("mobile-phones-accessories", "Mobile Phones & Accessories", "手机及配件"),
        ("audio-headphones", "Audio & Headphones", "影音与耳机"),
        ("tv-video", "TV & Video", "电视与影音"),
        ("cameras-photography", "Cameras & Photography", "相机与摄影"),
        ("wearable-technology", "Wearable Technology", "智能穿戴"),
        ("smart-home", "Smart Home", "智能家居"),
    ]),
    ("computers", "Computers", "电脑与配件", [
        ("laptops", "Laptops", "笔记本电脑"),
        ("desktops-monitors", "Desktops & Monitors", "台式机与显示器"),
        ("computer-components", "Computer Components", "电脑组件"),
        ("storage-networking", "Storage & Networking", "存储与网络"),
        ("keyboards-mice", "Keyboards & Mice", "键盘与鼠标"),
        ("printers-scanners", "Printers & Scanners", "打印机与扫描仪"),
    ]),
    ("home-kitchen", "Home & Kitchen", "家居与厨具", [
        ("kitchen-dining", "Kitchen & Dining", "厨房与餐厨"),
        ("home-decor", "Home Décor", "家居装饰"),
        ("furniture", "Furniture", "家具"),
        ("bedding-bath", "Bedding & Bath", "床品与卫浴"),
        ("storage-organization", "Storage & Organization", "收纳整理"),
        ("garden-outdoor", "Garden & Outdoor", "花园与户外家居"),
        ("home-appliances", "Home Appliances", "家用电器"),
    ]),
    ("fashion", "Clothing, Shoes & Jewelry", "服饰鞋包与珠宝", [
        ("womens-fashion", "Women's Fashion", "女装"),
        ("mens-fashion", "Men's Fashion", "男装"),
        ("kids-fashion", "Kids' Fashion", "童装"),
        ("shoes", "Shoes", "鞋靴"),
        ("bags-luggage", "Bags & Luggage", "箱包与旅行用品"),
        ("jewelry-watches", "Jewelry & Watches", "珠宝与腕表"),
    ]),
    ("beauty-personal-care", "Beauty & Personal Care", "美妆与个护", [
        ("skin-care", "Skin Care", "护肤"),
        ("makeup", "Makeup", "彩妆"),
        ("hair-care", "Hair Care", "美发护发"),
        ("fragrance", "Fragrance", "香水香氛"),
        ("personal-care", "Personal Care", "个人护理"),
        ("beauty-tools", "Beauty Tools", "美容工具"),
    ]),
    ("health-household", "Health & Household", "健康与家庭护理", [
        ("vitamins-supplements", "Vitamins & Supplements", "维生素与营养补充"),
        ("medical-supplies", "Medical Supplies", "医疗护理用品"),
        ("oral-care", "Oral Care", "口腔护理"),
        ("household-supplies", "Household Supplies", "家庭清洁用品"),
        ("wellness-relaxation", "Wellness & Relaxation", "健康与舒缓"),
        ("mobility-daily-living", "Mobility & Daily Living", "行动与生活辅助"),
    ]),
    ("grocery-gourmet", "Grocery & Gourmet Food", "食品与饮料", [
        ("snacks", "Snacks", "休闲零食"),
        ("coffee-tea", "Coffee & Tea", "咖啡与茶"),
        ("beverages", "Beverages", "饮料"),
        ("pantry-staples", "Pantry Staples", "粮油与厨房常备"),
        ("organic-health-foods", "Organic & Health Foods", "有机与健康食品"),
        ("gourmet-gifts", "Gourmet Gifts", "美食礼盒"),
    ]),
    ("baby", "Baby", "母婴用品", [
        ("baby-feeding", "Feeding", "喂养用品"),
        ("diapering", "Diapering", "尿裤与清洁"),
        ("nursery", "Nursery", "婴儿房用品"),
        ("baby-gear", "Baby Gear", "童车与出行"),
        ("baby-care", "Baby Care", "婴儿护理"),
        ("maternity", "Maternity", "孕产用品"),
    ]),
    ("toys-games", "Toys & Games", "玩具与游戏", [
        ("building-toys", "Building Toys", "积木与拼搭"),
        ("learning-education", "Learning & Education", "益智与教育"),
        ("dolls-figures", "Dolls & Action Figures", "玩偶与模型"),
        ("games-puzzles", "Games & Puzzles", "桌游与拼图"),
        ("outdoor-play", "Outdoor Play", "户外玩具"),
        ("rc-electronic-toys", "RC & Electronic Toys", "遥控与电子玩具"),
    ]),
    ("sports-outdoors", "Sports & Outdoors", "运动与户外", [
        ("fitness-training", "Fitness & Training", "健身训练"),
        ("outdoor-recreation", "Outdoor Recreation", "户外休闲"),
        ("camping-hiking", "Camping & Hiking", "露营与徒步"),
        ("cycling", "Cycling", "骑行"),
        ("team-sports", "Team Sports", "团队运动"),
        ("sportswear", "Sportswear", "运动服饰"),
    ]),
    ("pet-supplies", "Pet Supplies", "宠物用品", [
        ("dogs", "Dogs", "犬类用品"),
        ("cats", "Cats", "猫类用品"),
        ("aquatics", "Fish & Aquatics", "水族用品"),
        ("small-animals", "Small Animals", "小宠用品"),
        ("birds", "Birds", "鸟类用品"),
        ("pet-health", "Pet Health", "宠物健康"),
    ]),
    ("automotive", "Automotive", "汽车用品", [
        ("car-electronics", "Car Electronics", "车载电子"),
        ("interior-accessories", "Interior Accessories", "汽车内饰"),
        ("exterior-accessories", "Exterior Accessories", "汽车外饰"),
        ("automotive-tools", "Tools & Equipment", "维修工具与设备"),
        ("motorcycle", "Motorcycle", "摩托车用品"),
        ("car-care", "Car Care", "汽车养护"),
    ]),
    ("tools-home-improvement", "Tools & Home Improvement", "工具与家装", [
        ("power-tools", "Power Tools", "电动工具"),
        ("hand-tools", "Hand Tools", "手动工具"),
        ("electrical", "Electrical", "电工电气"),
        ("lighting", "Lighting", "灯具照明"),
        ("plumbing", "Plumbing", "管道与卫浴五金"),
        ("hardware", "Hardware", "五金配件"),
        ("safety-security", "Safety & Security", "安全与安防"),
    ]),
    ("office-products", "Office Products", "办公用品", [
        ("office-electronics", "Office Electronics", "办公电子"),
        ("stationery", "Stationery", "文具"),
        ("office-furniture", "Office Furniture", "办公家具"),
        ("paper-products", "Paper Products", "纸品"),
        ("writing-supplies", "Writing Supplies", "书写工具"),
        ("school-supplies", "School Supplies", "学习用品"),
    ]),
    ("books", "Books", "图书", [
        ("literature-fiction", "Literature & Fiction", "文学与小说"),
        ("business-economics", "Business & Economics", "商业与经济"),
        ("children-books", "Children's Books", "童书"),
        ("education-reference", "Education & Reference", "教育与工具书"),
        ("arts-photography-books", "Arts & Photography", "艺术与摄影"),
        ("lifestyle-books", "Lifestyle", "生活方式"),
    ]),
    ("arts-crafts-sewing", "Arts, Crafts & Sewing", "艺术、手工与缝纫", [
        ("art-supplies", "Art Supplies", "美术用品"),
        ("crafting", "Crafting", "手工制作"),
        ("sewing", "Sewing", "缝纫用品"),
        ("knitting-crochet", "Knitting & Crochet", "编织与钩针"),
        ("beading-jewelry-making", "Beading & Jewelry Making", "串珠与首饰制作"),
        ("party-decorations", "Party Decorations", "派对装饰"),
    ]),
    ("industrial-scientific", "Industrial & Scientific", "工业与科学用品", [
        ("lab-scientific", "Lab & Scientific", "实验与科学用品"),
        ("test-measurement", "Test & Measurement", "测试与测量"),
        ("packaging-shipping", "Packaging & Shipping", "包装与运输"),
        ("janitorial-sanitation", "Janitorial & Sanitation", "清洁与卫生"),
        ("food-service", "Food Service Equipment", "餐饮商用设备"),
        ("occupational-safety", "Occupational Safety", "职业安全"),
    ]),
    ("musical-instruments", "Musical Instruments", "乐器", [
        ("guitars", "Guitars", "吉他"),
        ("keyboards-pianos", "Keyboards & Pianos", "键盘与钢琴"),
        ("drums-percussion", "Drums & Percussion", "鼓与打击乐"),
        ("wind-instruments", "Wind Instruments", "管乐器"),
        ("studio-recording", "Studio Recording", "录音设备"),
        ("instrument-accessories", "Instrument Accessories", "乐器配件"),
    ]),
    ("video-games", "Video Games", "电子游戏", [
        ("game-consoles", "Game Consoles", "游戏主机"),
        ("console-games", "Console Games", "主机游戏"),
        ("pc-gaming", "PC Gaming", "电脑游戏"),
        ("gaming-accessories", "Gaming Accessories", "游戏配件"),
        ("vr-gaming", "VR Gaming", "VR 游戏"),
        ("retro-gaming", "Retro Gaming", "怀旧游戏"),
    ]),
]


def request_json(method: str, url: str, headers: dict[str, str], body=None):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        **headers, **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise RuntimeError(f"{method} {url} failed: {exc.code} {detail}") from exc


def main() -> None:
    token = os.environ["INTERNAL_TOKEN"]
    api_url = os.environ.get("PLATFORM_SERVICE_URL", "http://127.0.0.1:8000").rstrip("/")
    if "shop-catalog" in api_url:
        api_url = "http://api:8000"
    catalog_url = os.environ.get("CATALOG_SERVICE_URL", "http://shop-catalog:8000").rstrip("/")
    apply = os.environ.get("CATALOG_APPLY") == "1"
    internal = {"X-Internal-Token": token}
    tenant_id = request_json("GET", f"{api_url}/internal/platform/tenant", internal)["tenant_id"]
    headers = {**internal, "X-Platform-Tenant-ID": tenant_id}
    endpoint = f"{catalog_url}/internal/platform-admin/categories"
    payload = request_json("GET", endpoint, headers)
    rows = payload.get("categories", payload if isinstance(payload, list) else [])
    by_slug = {row["slug"]: row for row in rows}
    created = updated = unchanged = 0

    def ensure(slug: str, en: str, zh: str, parent_id: str, order: int) -> dict:
        nonlocal created, updated, unchanged
        row = by_slug.get(slug)
        names = {**((row or {}).get("names") or {}), "en": en, "zh-CN": zh}
        body = {"slug": slug, "name": en, "names": names,
                "description": "", "parent_id": parent_id,
                "sort_order": order, "active": True}
        if row is None:
            if not apply:
                created += 1
                return {"id": f"planned:{slug}", **body}
            row = request_json("POST", endpoint, headers, body)
            by_slug[slug] = row
            created += 1
            return row
        changed = any(row.get(key) != value for key, value in body.items())
        if changed:
            if apply:
                row = request_json("PUT", f"{endpoint}/{row['id']}", headers, body)
                by_slug[slug] = row
            updated += 1
        else:
            unchanged += 1
        return row

    for parent_order, (slug, en, zh, children) in enumerate(TAXONOMY, start=1):
        parent = ensure(slug, en, zh, "", parent_order * 100)
        for child_order, (child_slug, child_en, child_zh) in enumerate(children, start=1):
            ensure(child_slug, child_en, child_zh, parent["id"], parent_order * 100 + child_order)

    if apply:
        from thor_platform.simple_cache import invalidate_prefix
        asyncio.run(invalidate_prefix("cat:tree:"))
        asyncio.run(invalidate_prefix(f"cat:list:{tenant_id}|"))
        final_payload = request_json("GET", endpoint, headers)
        final_rows = final_payload.get("categories", final_payload if isinstance(final_payload, list) else [])
        parent_ids = {row["id"] for row in final_rows if not row.get("parent_id") and row.get("active")}
        child_count = sum(1 for row in final_rows if row.get("parent_id") in parent_ids and row.get("active"))
        result = {"applied": True, "created": created, "updated": updated,
                  "unchanged": unchanged, "active_parents": len(parent_ids),
                  "active_children": child_count, "total_rows": len(final_rows)}
    else:
        result = {"applied": False, "would_create": created, "would_update": updated,
                  "unchanged": unchanged, "planned_parents": len(TAXONOMY),
                  "planned_children": sum(len(item[3]) for item in TAXONOMY)}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
