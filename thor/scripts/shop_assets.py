"""商品图片映射：商品名 -> 本地图片文件（由批量上架脚本上传后换 URL）。

图片为专业棚拍风格产品图（900px JPEG，单张 <100KB，满足 2MB 上传限制）。
"""
from pathlib import Path

IMG_DIR = Path(__file__).resolve().parent / "product_images"

IMAGES = {
    # Consumer Electronics
    "TWS Wireless Earbuds V5.3 ANC": "prod_tws_earbuds.jpg",
    "Portable Power Bank 10000mAh 22.5W": "prod_power_bank.jpg",
    'Smart Fitness Watch 1.8" AMOLED': "prod_smart_watch.jpg",
    "USB-C Fast Charging Cable 3-Pack 1m": "prod_usb_cable.jpg",
    "Mini LED Projector 1080P WiFi": "prod_projector.jpg",
    "Wireless Charger Pad 15W Qi": "prod_wireless_charger.jpg",
    "Bluetooth Speaker IPX7 Waterproof": "prod_bt_speaker.jpg",
    "HD Webcam 1080P with Noise-Cancelling Mic": "prod_webcam.jpg",
    # Home & Garden
    "Stainless Steel Vacuum Flask 500ml": "prod_vacuum_flask.jpg",
    "RGB LED Strip Lights 5m Smart": "prod_led_strip.jpg",
    "Silicone Kitchen Utensil Set 12pcs": "prod_utensil_set.jpg",
    "Aromatherapy Essential Oil Diffuser 300ml": "prod_diffuser.jpg",
    "Foldable Fabric Storage Box 3-Pack": "prod_storage_box.jpg",
    "Solar Garden Path Lights 4-Pack": "prod_garden_lights.jpg",
    "Non-stick Frying Pan Set 3pcs": "prod_frying_pan.jpg",
    # Apparel & Accessories
    "Men's Oversized Cotton T-Shirt 220g": "prod_tshirt.jpg",
    "Women's High-Waist Yoga Leggings": "prod_leggings.jpg",
    "Classic Cotton Baseball Cap": "prod_baseball_cap.jpg",
    "Unisex Zip-Up Hoodie 380g Fleece": "prod_hoodie.jpg",
    "Polarized Sunglasses UV400 Unisex": "prod_sunglasses.jpg",
    # Bags & Cases
    'Business Laptop Backpack 15.6" Anti-Theft': "prod_backpack.jpg",
    "Crossbody Sling Chest Bag": "prod_sling_bag.jpg",
    "Travel Packing Cubes 6-Piece Set": "prod_packing_cubes.jpg",
    'Hard-Shell Carry-On Suitcase 20" TSA': "prod_suitcase.jpg",
    "PU Leather Wallet Phone Case": "prod_wallet_case.jpg",
    # Beauty & Personal Care
    "Vitamin C Brightening Serum 30ml": "prod_serum.jpg",
    "Makeup Brush Set 10pcs with Bag": "prod_makeup_brushes.jpg",
    "Jade Roller & Gua Sha Face Lift Set": "prod_jade_roller.jpg",
    "Mini Hair Straightener Ceramic": "prod_hair_straightener.jpg",
    "LED Nail Lamp 48W UV/LED Dual Source": "prod_nail_lamp.jpg",
    # Sports & Outdoors
    "TPE Yoga Mat 6mm Non-Slip": "prod_yoga_mat.jpg",
    "Resistance Bands Set 5 Levels": "prod_resistance_bands.jpg",
    "Insulated Sports Water Bottle 750ml": "prod_water_bottle.jpg",
    "2-Person Dome Camping Tent Waterproof": "prod_camping_tent.jpg",
    "Half-Finger Cycling Gloves Gel Padded": "prod_cycling_gloves.jpg",
    # Toys & Hobbies
    "Micro Building Blocks Set 1000pcs": "prod_building_blocks.jpg",
    "RC Off-Road Car 4WD 2.4GHz": "prod_rc_car.jpg",
    "Magnetic Building Tiles 64pcs": "prod_magnetic_tiles.jpg",
    "Giant Plush Bear 40cm": "prod_plush_bear.jpg",
    "Adult Jigsaw Puzzle 1000pcs": "prod_jigsaw.jpg",
    # Vehicle Parts & Accessories
    "Magnetic Car Phone Holder 360°": "prod_car_phone_holder.jpg",
    "Portable Car Vacuum Cleaner 120W": "prod_car_vacuum.jpg",
    "Dash Cam 1080P Night Vision": "prod_dash_cam.jpg",
    "Portable Tire Inflator Digital 150PSI": "prod_tire_inflator.jpg",
    # Jewelry & Watches
    "Men's Stainless Steel Quartz Watch": "prod_steel_watch.jpg",
    "925 Sterling Silver Necklace": "prod_silver_necklace.jpg",
    "Freshwater Pearl Stud Earrings": "prod_pearl_earrings.jpg",
    "Silicone Watch Band 22mm Quick-Release": "prod_watch_band.jpg",
    # Office & School Supplies
    "Gel Pen Set 12 Colors 0.5mm": "prod_gel_pens.jpg",
    "A5 PU Leather Notebook with Pen": "prod_notebook.jpg",
    "Bamboo Desk Organizer with Drawer": "prod_desk_organizer.jpg",
    "Slim Wireless Mouse 2.4G Silent": "prod_wireless_mouse.jpg",
    "Aluminum Phone Stand Foldable": "prod_phone_stand.jpg",
    # Tools & Hardware
    "Cordless Drill 12V 2-Speed with 2 Batteries": "prod_cordless_drill.jpg",
    "Precision Screwdriver Set 45-in-1": "prod_screwdriver_set.jpg",
    "Laser Distance Meter 40m Digital": "prod_laser_meter.jpg",
    "Digital Multimeter Auto-Ranging": "prod_multimeter.jpg",
    # Pet Supplies
    "Smart Pet Water Fountain 2L": "prod_pet_fountain.jpg",
    "No-Pull Dog Harness Reflective": "prod_dog_harness.jpg",
    "Slow Feeder Dog Bowl Anti-Choke": "prod_slow_feeder.jpg",
    "Self-Cleaning Pet Grooming Brush": "prod_grooming_brush.jpg",
    "Cat Scratching Post Tower 45cm": "prod_scratching_post.jpg",
}
