"""批量导入阿里国际站风格商品数据（幂等，可重复执行）。

参考 Alibaba.com 热门类目（消费电子 / 家居园艺 / 服装 / 箱包 / 美妆 /
运动户外 / 玩具 / 汽配 / 珠宝饰品 / 办公文教 / 工具五金 / 宠物用品），
批量上架分类 + 商品 + SKU 规格，让商城具备真实跨境铺货观感。

    python scripts/bulk_seed_alibaba.py

规则：
- 分类按 slug 幂等；商品按 name 幂等；规格按 sku（租户内唯一）幂等。
- 已存在的商品只更新字段，不会重复创建，也不会删除旧商品。
- 有规格（variants）的商品，库存下沉到规格层，主档 stock 置 0。
- 收款渠道统一 stripe（实体商品），币种 USD。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select                                    # noqa: E402

from app.domain.models import (Product, ProductVariant,          # noqa: E402
                               ShopCategory)
from app.api.routes_shop import platform_tenant_id               # noqa: E402
from app.infra.db import session_factory                         # noqa: E402

# 分类参考阿里国际站一级行业，sort_order 从 40 起排，避免覆盖既有分类
CATEGORIES = [
    {"slug": "consumer-electronics", "name": "Consumer Electronics",
     "sort_order": 40, "description": "Earbuds, chargers, wearables and more."},
    {"slug": "home-garden", "name": "Home & Garden",
     "sort_order": 50, "description": "Kitchen, storage and garden essentials."},
    {"slug": "apparel", "name": "Apparel & Accessories",
     "sort_order": 60, "description": "Everyday clothing, caps and eyewear."},
    {"slug": "bags-cases", "name": "Bags & Cases",
     "sort_order": 70, "description": "Backpacks, totes, luggage and cases."},
    {"slug": "beauty-care", "name": "Beauty & Personal Care",
     "sort_order": 80, "description": "Skincare tools and beauty accessories."},
    {"slug": "sports-outdoors", "name": "Sports & Outdoors",
     "sort_order": 90, "description": "Fitness gear and camping supplies."},
    {"slug": "toys-hobbies", "name": "Toys & Hobbies",
     "sort_order": 100, "description": "Building sets, RC toys and puzzles."},
    {"slug": "auto-accessories", "name": "Vehicle Parts & Accessories",
     "sort_order": 110, "description": "In-car electronics and accessories."},
    {"slug": "jewelry-watches", "name": "Jewelry & Watches",
     "sort_order": 120, "description": "Fashion jewelry and watch bands."},
    {"slug": "office-school", "name": "Office & School Supplies",
     "sort_order": 130, "description": "Stationery and desk accessories."},
    {"slug": "tools-hardware", "name": "Tools & Hardware",
     "sort_order": 140, "description": "Power tools and hand tool kits."},
    {"slug": "pet-supplies", "name": "Pet Supplies",
     "sort_order": 150, "description": "Feeding, grooming and play gear."},
]


def _v(sku, options, stock, price=0, weight=0):
    return {"sku": sku, "options": options, "stock": stock,
            "price_cents": price, "weight_g": weight}


def _colors(sku_prefix, colors, stock, price=0):
    """同一商品按颜色铺 SKU 的快捷方式。"""
    return [_v(f"{sku_prefix}-{code}", {"Color": label}, stock, price)
            for code, label in colors]


# 每条：name / description / price_cents / stock / weight_g / category
# 可选：option_names + variants（有规格时主档 stock 会被置 0）
PRODUCTS = [
    # ---------------- Consumer Electronics ----------------
    {"name": "TWS Wireless Earbuds V5.3 ANC",
     "description": "True-wireless earbuds with active noise cancelling, "
                    "30h total battery and touch control. OEM logo supported.",
     "price_cents": 1299, "stock": 0, "weight_g": 60,
     "category": "consumer-electronics", "option_names": ["Color"],
     "variants": _colors("TWS-EB", [("BK", "Black"), ("WH", "White"),
                                     ("BL", "Blue")], 200)},
    {"name": "Portable Power Bank 10000mAh 22.5W",
     # 认证标志只能由录入的证书支撑，种子数据没有证书就不写认证声明
     "description": "Slim 10000mAh power bank with PD fast charging and "
                    "dual USB output. Over-charge and short-circuit protection.",
     "price_cents": 999, "stock": 0, "weight_g": 220,
     "category": "consumer-electronics", "option_names": ["Color"],
     "variants": _colors("PB-10K", [("BK", "Black"), ("WH", "White"),
                                     ("PK", "Pink")], 150)},
    {"name": "Smart Fitness Watch 1.8\" AMOLED",
     "description": "1.8-inch AMOLED smart watch with heart-rate, SpO2 and "
                    "100+ sport modes. Custom watch faces available.",
     "price_cents": 1999, "stock": 0, "weight_g": 90,
     "category": "consumer-electronics", "option_names": ["Band Color"],
     "variants": [_v("FW-AM-BK", {"Band Color": "Black"}, 120),
                  _v("FW-AM-SV", {"Band Color": "Silver"}, 120),
                  _v("FW-AM-RD", {"Band Color": "Red"}, 80)]},
    {"name": "USB-C Fast Charging Cable 3-Pack 1m",
     "description": "Braided nylon USB-A to USB-C cables, 3A fast charge, "
                    "10,000+ bend lifespan.",
     "price_cents": 599, "stock": 500, "weight_g": 80,
     "category": "consumer-electronics"},
    {"name": "Mini LED Projector 1080P WiFi",
     "description": "Portable LED projector with native 1080P, WiFi "
                    "screen-mirroring and built-in speaker.",
     "price_cents": 7999, "stock": 80, "weight_g": 1200,
     "category": "consumer-electronics"},
    {"name": "Wireless Charger Pad 15W Qi",
     "description": "15W Qi-certified wireless charging pad with "
                    "anti-slip surface and LED indicator.",
     "price_cents": 799, "stock": 260, "weight_g": 120,
     "category": "consumer-electronics"},
    {"name": "Bluetooth Speaker IPX7 Waterproof",
     "description": "10W portable Bluetooth speaker, IPX7 waterproof with "
                    "TWS pairing and 12h playtime.",
     "price_cents": 1599, "stock": 0, "weight_g": 480,
     "category": "consumer-electronics", "option_names": ["Color"],
     "variants": _colors("SPK-X7", [("BK", "Black"), ("RD", "Red"),
                                     ("TL", "Teal")], 140)},
    {"name": "HD Webcam 1080P with Noise-Cancelling Mic",
     "description": "Plug-and-play 1080P/30fps webcam with dual mics and "
                    "privacy cover, ideal for meetings.",
     "price_cents": 1399, "stock": 180, "weight_g": 160,
     "category": "consumer-electronics"},

    # ---------------- Home & Garden ----------------
    {"name": "Stainless Steel Vacuum Flask 500ml",
     "description": "Double-wall 304 stainless steel flask, keeps drinks "
                    "hot 12h / cold 24h. Laser engraving available.",
     "price_cents": 1199, "stock": 0, "weight_g": 350,
     "category": "home-garden", "option_names": ["Color"],
     "variants": _colors("VF-500", [("SV", "Silver"), ("BK", "Matte Black"),
                                     ("GR", "Sage Green")], 220)},
    {"name": "RGB LED Strip Lights 5m Smart",
     "description": "App-controlled RGB strip with music sync, cuttable, "
                    "self-adhesive backing. Remote included.",
     "price_cents": 1099, "stock": 300, "weight_g": 240,
     "category": "home-garden"},
    {"name": "Silicone Kitchen Utensil Set 12pcs",
     "description": "Heat-resistant BPA-free silicone utensil set with "
                    "wooden handles and holder.",
     "price_cents": 1899, "stock": 160, "weight_g": 1300,
     "category": "home-garden"},
    {"name": "Aromatherapy Essential Oil Diffuser 300ml",
     "description": "Ultrasonic diffuser with 7-color night light and "
                    "auto shut-off, whisper quiet.",
     "price_cents": 1499, "stock": 200, "weight_g": 450,
     "category": "home-garden"},
    {"name": "Foldable Fabric Storage Box 3-Pack",
     "description": "Collapsible non-woven storage bins with lids and "
                    "labels, saves space when flat.",
     "price_cents": 1299, "stock": 240, "weight_g": 900,
     "category": "home-garden"},
    {"name": "Solar Garden Path Lights 4-Pack",
     "description": "Waterproof solar LED path lights, auto on at dusk, "
                    "up to 10h runtime. No wiring needed.",
     "price_cents": 1699, "stock": 180, "weight_g": 1000,
     "category": "home-garden"},
    {"name": "Non-stick Frying Pan Set 3pcs",
     "description": "Granite-coated aluminum frying pans, PFOA-free, "
                    "suitable for all stovetops including induction.",
     "price_cents": 2999, "stock": 90, "weight_g": 2200,
     "category": "home-garden"},

    # ---------------- Apparel & Accessories ----------------
    {"name": "Men's Oversized Cotton T-Shirt 220g",
     "description": "220gsm heavyweight combed cotton tee, drop shoulder "
                    "fit. Custom print and labels available.",
     "price_cents": 899, "stock": 0, "weight_g": 250,
     "category": "apparel", "option_names": ["Size", "Color"],
     "variants": [_v(f"TEE-{s}{c[0]}", {"Size": s, "Color": c[1]}, 60)
                  for s in ["S", "M", "L", "XL"]
                  for c in [("BK", "Black"), ("WH", "White"),
                            ("BG", "Beige")]]},
    {"name": "Women's High-Waist Yoga Leggings",
     "description": "Buttery-soft squat-proof leggings with tummy control, "
                    "4-way stretch nylon-spandex.",
     "price_cents": 1199, "stock": 0, "weight_g": 220,
     "category": "apparel", "option_names": ["Size", "Color"],
     "variants": [_v(f"YLG-{s}{c[0]}", {"Size": s, "Color": c[1]}, 50)
                  for s in ["S", "M", "L"]
                  for c in [("BK", "Black"), ("GY", "Grey"),
                            ("NV", "Navy")]]},
    {"name": "Classic Cotton Baseball Cap",
     "description": "6-panel washed cotton cap with adjustable metal "
                    "buckle. 3D embroidery supported.",
     "price_cents": 699, "stock": 0, "weight_g": 90,
     "category": "apparel", "option_names": ["Color"],
     "variants": _colors("CAP-CT", [("BK", "Black"), ("KH", "Khaki"),
                                     ("WH", "White"), ("NV", "Navy")], 250)},
    {"name": "Unisex Zip-Up Hoodie 380g Fleece",
     "description": "380gsm fleece-lined hoodie with YKK-style zipper and "
                    "double-lined hood.",
     "price_cents": 1899, "stock": 0, "weight_g": 620,
     "category": "apparel", "option_names": ["Size", "Color"],
     "variants": [_v(f"HD-{s}{c[0]}", {"Size": s, "Color": c[1]}, 40)
                  for s in ["M", "L", "XL"]
                  for c in [("BK", "Black"), ("GY", "Grey")]]},
    {"name": "Polarized Sunglasses UV400 Unisex",
     "description": "TR90 frame polarized sunglasses, lightweight and "
                    "UV400 protection. Case included.",
     "price_cents": 999, "stock": 280, "weight_g": 60,
     "category": "apparel"},

    # ---------------- Bags & Cases ----------------
    {"name": "Business Laptop Backpack 15.6\" Anti-Theft",
     "description": "Water-repellent backpack with USB charging port, "
                    "TSA lock and padded laptop sleeve.",
     "price_cents": 2299, "stock": 140, "weight_g": 850,
     "category": "bags-cases"},
    {"name": "Crossbody Sling Chest Bag",
     "description": "Compact anti-theft sling bag with earphone hole and "
                    "hidden pocket, fits 9.7\" tablet.",
     "price_cents": 1399, "stock": 0, "weight_g": 320,
     "category": "bags-cases", "option_names": ["Color"],
     "variants": _colors("SLING", [("BK", "Black"), ("GY", "Grey"),
                                    ("BL", "Blue")], 160)},
    {"name": "Travel Packing Cubes 6-Piece Set",
     "description": "Lightweight packing organizers with mesh tops and "
                    "double zippers, machine washable.",
     "price_cents": 1499, "stock": 200, "weight_g": 450,
     "category": "bags-cases"},
    {"name": "Hard-Shell Carry-On Suitcase 20\" TSA",
     "description": "PC+ABS spinner suitcase with TSA lock, silent "
                    "double wheels and expandable design.",
     "price_cents": 5999, "stock": 60, "weight_g": 3200,
     "category": "bags-cases"},
    {"name": "PU Leather Wallet Phone Case",
     "description": "Flip wallet case with card slots and kickstand, "
                    "fits multiple phone models.",
     "price_cents": 799, "stock": 320, "weight_g": 80,
     "category": "bags-cases"},

    # ---------------- Beauty & Personal Care ----------------
    {"name": "Vitamin C Brightening Serum 30ml",
     "description": "20% vitamin C serum with hyaluronic acid, private "
                    "label and custom packaging available.",
     "price_cents": 899, "stock": 400, "weight_g": 120,
     "category": "beauty-care"},
    {"name": "Makeup Brush Set 10pcs with Bag",
     "description": "Premium synthetic fiber brushes with marble handles, "
                    "packed in PU travel pouch.",
     "price_cents": 1299, "stock": 220, "weight_g": 280,
     "category": "beauty-care"},
    {"name": "Jade Roller & Gua Sha Face Lift Set",
     "description": "Natural jade facial roller and gua sha board set for "
                    "lymphatic massage. Gift box ready.",
     "price_cents": 999, "stock": 260, "weight_g": 250,
     "category": "beauty-care"},
    {"name": "Mini Hair Straightener Ceramic",
     "description": "Portable ceramic flat iron, heats to 200°C in 60s, "
                    "dual voltage for travel.",
     "price_cents": 1399, "stock": 180, "weight_g": 260,
     "category": "beauty-care"},
    {"name": "LED Nail Lamp 48W UV/LED Dual Source",
     "description": "Fast-curing nail lamp with auto sensor and 4 timer "
                    "settings, fits both hands.",
     "price_cents": 1699, "stock": 150, "weight_g": 420,
     "category": "beauty-care"},

    # ---------------- Sports & Outdoors ----------------
    {"name": "TPE Yoga Mat 6mm Non-Slip",
     "description": "Eco-friendly TPE double-layer mat with alignment "
                    "lines and carry strap. SGS tested.",
     "price_cents": 1399, "stock": 0, "weight_g": 850,
     "category": "sports-outdoors", "option_names": ["Color"],
     "variants": _colors("YMAT", [("PP", "Purple"), ("TL", "Teal"),
                                   ("PK", "Pink"), ("GY", "Grey")], 150)},
    {"name": "Resistance Bands Set 5 Levels",
     "description": "Latex loop bands with 5 resistance levels, door "
                    "anchor, handles and carry bag included.",
     "price_cents": 1199, "stock": 240, "weight_g": 600,
     "category": "sports-outdoors"},
    {"name": "Insulated Sports Water Bottle 750ml",
     "description": "Powder-coated stainless bottle with leak-proof lid "
                    "and carabiner, keeps cold 24h.",
     "price_cents": 1099, "stock": 0, "weight_g": 380,
     "category": "sports-outdoors", "option_names": ["Color"],
     "variants": _colors("WB-750", [("BK", "Black"), ("BL", "Blue"),
                                     ("RD", "Red")], 200)},
    {"name": "2-Person Dome Camping Tent Waterproof",
     "description": "3-season dome tent, PU2000mm rainfly, quick setup "
                    "under 5 minutes. Packed weight 2.4kg.",
     "price_cents": 3999, "stock": 70, "weight_g": 2400,
     "category": "sports-outdoors"},
    {"name": "Half-Finger Cycling Gloves Gel Padded",
     "description": "Breathable gel-padded cycling gloves with "
                    "anti-slip palm and pull-off tabs.",
     "price_cents": 799, "stock": 0, "weight_g": 70,
     "category": "sports-outdoors", "option_names": ["Size"],
     "variants": [_v(f"CGV-{s}", {"Size": s}, 120)
                  for s in ["S", "M", "L", "XL"]]},

    # ---------------- Toys & Hobbies ----------------
    {"name": "Micro Building Blocks Set 1000pcs",
     "description": "Compatible micro-brick set in assorted themes, "
                    "develops focus and creativity. Smooth burr-free edges.",
     "price_cents": 1799, "stock": 180, "weight_g": 700,
     "category": "toys-hobbies"},
    {"name": "RC Off-Road Car 4WD 2.4GHz",
     "description": "1:16 remote-control truck, 20km/h top speed, "
                    "rechargeable battery and all-terrain tires.",
     "price_cents": 2999, "stock": 120, "weight_g": 1100,
     "category": "toys-hobbies"},
    {"name": "Magnetic Building Tiles 64pcs",
     "description": "Strong-magnet translucent tiles set with wheels, "
                    "STEM toy for ages 3+. Storage bag included.",
     "price_cents": 2499, "stock": 140, "weight_g": 1500,
     "category": "toys-hobbies"},
    {"name": "Giant Plush Bear 40cm",
     "description": "Soft PP-cotton plush teddy bear with embroidered "
                    "eyes, safe for kids. Custom colors available.",
     "price_cents": 1299, "stock": 200, "weight_g": 500,
     "category": "toys-hobbies"},
    {"name": "Adult Jigsaw Puzzle 1000pcs",
     "description": "Premium thick-cardboard puzzle with landscape art, "
                    "precise cut pieces and poster included.",
     "price_cents": 999, "stock": 220, "weight_g": 800,
     "category": "toys-hobbies"},

    # ---------------- Vehicle Parts & Accessories ----------------
    {"name": "Magnetic Car Phone Holder 360°",
     "description": "Strong N52 magnet dashboard mount, one-hand "
                    "operation, fits all smartphones.",
     "price_cents": 699, "stock": 300, "weight_g": 90,
     "category": "auto-accessories"},
    {"name": "Portable Car Vacuum Cleaner 120W",
     "description": "Handheld 12V car vacuum with HEPA filter and 3 "
                    "attachments, wet & dry use.",
     "price_cents": 1899, "stock": 150, "weight_g": 700,
     "category": "auto-accessories"},
    {"name": "Dash Cam 1080P Night Vision",
     "description": "170° wide-angle dash camera with loop recording, "
                    "G-sensor and parking monitor.",
     "price_cents": 2599, "stock": 130, "weight_g": 180,
     "category": "auto-accessories"},
    {"name": "Portable Tire Inflator Digital 150PSI",
     "description": "Cordless air compressor with digital gauge and "
                    "auto shut-off, USB-C rechargeable.",
     "price_cents": 2799, "stock": 110, "weight_g": 850,
     "category": "auto-accessories"},

    # ---------------- Jewelry & Watches ----------------
    {"name": "Men's Stainless Steel Quartz Watch",
     "description": "Minimalist quartz watch with 316L steel case and "
                    "3ATM water resistance. Gift box included.",
     "price_cents": 1999, "stock": 0, "weight_g": 130,
     "category": "jewelry-watches", "option_names": ["Dial Color"],
     "variants": [_v("SSW-BK", {"Dial Color": "Black"}, 100),
                  _v("SSW-BL", {"Dial Color": "Blue"}, 100),
                  _v("SSW-WH", {"Dial Color": "White"}, 80)]},
    {"name": "925 Sterling Silver Necklace",
     "description": "Rhodium-plated sterling silver pendant necklace, "
                    "hypoallergenic, adjustable chain.",
     "price_cents": 1499, "stock": 200, "weight_g": 30,
     "category": "jewelry-watches"},
    {"name": "Freshwater Pearl Stud Earrings",
     "description": "Natural freshwater pearl studs with S925 posts, "
                    "8-9mm AAA grade pearls.",
     "price_cents": 1299, "stock": 180, "weight_g": 20,
     "category": "jewelry-watches"},
    {"name": "Silicone Watch Band 22mm Quick-Release",
     "description": "Soft breathable silicone strap with quick-release "
                    "pins, fits 22mm lugs.",
     "price_cents": 599, "stock": 0, "weight_g": 25,
     "category": "jewelry-watches", "option_names": ["Color"],
     "variants": _colors("BAND-22", [("BK", "Black"), ("NV", "Navy"),
                                      ("PK", "Pink"), ("GN", "Green")], 240)},

    # ---------------- Office & School Supplies ----------------
    {"name": "Gel Pen Set 12 Colors 0.5mm",
     "description": "Smooth-flow quick-dry gel pens, retractable with "
                    "cushion grip. Refills available.",
     "price_cents": 699, "stock": 350, "weight_g": 180,
     "category": "office-school"},
    {"name": "A5 PU Leather Notebook with Pen",
     "description": "Dotted 100gsm pages, elastic closure and pen loop. "
                    "Custom foil logo supported.",
     "price_cents": 899, "stock": 280, "weight_g": 350,
     "category": "office-school"},
    {"name": "Bamboo Desk Organizer with Drawer",
     "description": "Multi-compartment bamboo organizer for pens, phone "
                    "and stationery, easy assembly.",
     "price_cents": 1599, "stock": 140, "weight_g": 1100,
     "category": "office-school"},
    {"name": "Slim Wireless Mouse 2.4G Silent",
     "description": "Ergonomic silent-click mouse, adjustable DPI and "
                    "nano receiver, AA battery powered.",
     "price_cents": 999, "stock": 240, "weight_g": 80,
     "category": "office-school"},
    {"name": "Aluminum Phone Stand Foldable",
     "description": "CNC-machined aluminum stand, anti-slip silicone, "
                    "fits phones and small tablets.",
     "price_cents": 899, "stock": 260, "weight_g": 200,
     "category": "office-school"},

    # ---------------- Tools & Hardware ----------------
    {"name": "Cordless Drill 12V 2-Speed with 2 Batteries",
     "description": "18+1 torque settings, LED work light and quick "
                    "chuck. 31pc bit set included.",
     "price_cents": 3299, "stock": 100, "weight_g": 1600,
     "category": "tools-hardware"},
    {"name": "Precision Screwdriver Set 45-in-1",
     "description": "Magnetic repair toolkit with S2 steel bits for "
                    "phones, laptops and glasses.",
     "price_cents": 1299, "stock": 220, "weight_g": 450,
     "category": "tools-hardware"},
    {"name": "Laser Distance Meter 40m Digital",
     "description": "±2mm accuracy laser tape with area/volume modes and "
                    "backlit display.",
     "price_cents": 2199, "stock": 130, "weight_g": 150,
     "category": "tools-hardware"},
    {"name": "Digital Multimeter Auto-Ranging",
     "description": "AC/DC voltage, resistance and continuity tester with "
                    "NCV detection and hold function.",
     "price_cents": 1699, "stock": 150, "weight_g": 300,
     "category": "tools-hardware"},

    # ---------------- Pet Supplies ----------------
    {"name": "Smart Pet Water Fountain 2L",
     "description": "Ultra-quiet circulation fountain with triple "
                    "filtration and level window.",
     "price_cents": 1999, "stock": 140, "weight_g": 800,
     "category": "pet-supplies"},
    {"name": "No-Pull Dog Harness Reflective",
     "description": "Adjustable step-in harness with reflective stitching "
                    "and front/back leash clips.",
     "price_cents": 999, "stock": 0, "weight_g": 150,
     "category": "pet-supplies", "option_names": ["Size", "Color"],
     "variants": [_v(f"DH-{s}{c[0]}", {"Size": s, "Color": c[1]}, 80)
                  for s in ["S", "M", "L"]
                  for c in [("BK", "Black"), ("RD", "Red"),
                            ("BL", "Blue")]]},
    {"name": "Slow Feeder Dog Bowl Anti-Choke",
     "description": "Food-grade PP maze bowl slows eating up to 10x, "
                    "non-slip base, dishwasher safe.",
     "price_cents": 799, "stock": 220, "weight_g": 280,
     "category": "pet-supplies"},
    {"name": "Self-Cleaning Pet Grooming Brush",
     "description": "One-click retractable slicker brush for cats and "
                    "dogs, gentle on skin.",
     "price_cents": 899, "stock": 240, "weight_g": 160,
     "category": "pet-supplies"},
    {"name": "Cat Scratching Post Tower 45cm",
     "description": "Sisal-wrapped scratching post with plush base and "
                    "dangling ball toy.",
     "price_cents": 1899, "stock": 90, "weight_g": 1800,
     "category": "pet-supplies"},
]


async def bulk_seed() -> None:
    async with session_factory() as db:
        ptid = await platform_tenant_id(db)
        print(f"platform tenant: {ptid}")

        cat_by_slug: dict[str, ShopCategory] = {}
        for spec in CATEGORIES:
            c = await db.scalar(select(ShopCategory).where(
                ShopCategory.tenant_id == ptid,
                ShopCategory.slug == spec["slug"]))
            if c:
                for k, v in spec.items():
                    setattr(c, k, v)
            else:
                c = ShopCategory(tenant_id=ptid, **spec)
                db.add(c)
                await db.flush()
                print(f"created category: {spec['slug']}")
            cat_by_slug[spec["slug"]] = c

        created_p = updated_p = created_v = updated_v = 0
        for spec in PRODUCTS:
            spec = dict(spec)
            cat_slug = spec.pop("category")
            variants = spec.pop("variants", [])
            if variants:
                spec["stock"] = 0  # 库存下沉到规格层
            fields = dict(spec, payment_provider="stripe", active=True,
                          currency="USD",
                          category_id=cat_by_slug[cat_slug].id,
                          zone_id=None)
            p = await db.scalar(select(Product).where(
                Product.tenant_id == ptid, Product.name == spec["name"]))
            if p:
                for k, v in fields.items():
                    setattr(p, k, v)
                updated_p += 1
            else:
                p = Product(tenant_id=ptid, **fields)
                db.add(p)
                await db.flush()
                created_p += 1

            for i, vs in enumerate(variants):
                sku = vs["sku"]
                v = await db.scalar(select(ProductVariant).where(
                    ProductVariant.tenant_id == ptid,
                    ProductVariant.sku == sku))
                vfields = dict(product_id=p.id, sku=sku,
                               options=vs["options"], stock=vs["stock"],
                               price_cents=vs.get("price_cents", 0),
                               weight_g=vs.get("weight_g", 0),
                               sort_order=i, active=True)
                if v:
                    for k, val in vfields.items():
                        setattr(v, k, val)
                    updated_v += 1
                else:
                    db.add(ProductVariant(tenant_id=ptid, **vfields))
                    created_v += 1

        await db.commit()
        print(f"\ncategories: {len(cat_by_slug)} upserted")
        print(f"products: {created_p} created / {updated_p} updated")
        print(f"variants: {created_v} created / {updated_v} updated")
        print("bulk seed complete")


if __name__ == "__main__":
    asyncio.run(bulk_seed())
