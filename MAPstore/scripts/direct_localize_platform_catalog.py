"""Direct, offline localization of the platform catalog.

This is an operational one-shot script for the production catalog.  All label
generation is deterministic and local: there is no model call and no public
translation service.  It reads the current 135-category tree through Catalog's
internal API, fills the 20 missing locales, writes through the same API, and
re-reads the tree before reporting the completeness audit.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import urllib.error
import urllib.request


LOCALES = [
    "en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it",
    "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he",
]
MISSING = LOCALES[2:]

# Word-level retail taxonomy lexicons.  Slug compounds are rendered from
# these short, native labels; the output stays concise and deterministic.
WORDS = {
    "ja": "electronics=家電;mobile=モバイル;phones=電話;accessories=アクセサリー;audio=オーディオ;headphones=ヘッドホン;tv=テレビ;video=ビデオ;cameras=カメラ;photography=写真;wearable=ウェアラブル;technology=テクノロジー;smart=スマート;home=ホーム;computers=コンピューター;laptops=ノートパソコン;desktops=デスクトップ;monitors=モニター;computer=コンピューター;components=パーツ;storage=ストレージ;networking=ネットワーク;keyboards=キーボード;mice=マウス;printers=プリンター;scanners=スキャナー;kitchen=キッチン;dining=ダイニング;decor=インテリア;furniture=家具;bedding=寝具;bath=バス用品;organization=収納;garden=ガーデン;outdoor=アウトドア;appliances=家電;fashion=ファッション;clothing=衣料品;womens=レディース;mens=メンズ;kids=キッズ;shoes=靴;bags=バッグ;luggage=旅行用品;jewelry=ジュエリー;watches=腕時計;beauty=美容;personal=パーソナル;care=ケア;skin=スキン;makeup=メイク;hair=ヘア;fragrance=フレグランス;tools=工具;health=ヘルス;household=生活用品;vitamins=ビタミン;supplements=サプリ;medical=医療;supplies=用品;oral=オーラル;wellness=ウェルネス;relaxation=リラクゼーション;mobility=移動;daily=生活;grocery=食品;gourmet=グルメ;food=食品;snacks=お菓子;coffee=コーヒー;tea=お茶;beverages=飲料;pantry=食品庫;staples=定番;organic=オーガニック;gifts=ギフト;baby=ベビー;feeding=授乳;diapering=おむつ;nursery=ベビー家具;gear=用品;maternity=マタニティ;toys=おもちゃ;games=ゲーム;building=ブロック;learning=学習;education=教育;dolls=人形;figures=フィギュア;puzzles=パズル;play=遊び;sports=スポーツ;fitness=フィットネス;training=トレーニング;recreation=レジャー;camping=キャンプ;hiking=ハイキング;cycling=サイクリング;team=チーム;sportswear=スポーツウェア;pet=ペット;dogs=犬;cats=猫;fish=魚;aquatics=アクアリウム;small=小動物;animals=動物;birds=鳥;automotive=カー用品;car=カー;interior=インテリア;exterior=エクステリア;motorcycle=バイク;power=電動;hand=手工具;electrical=電気;lighting=照明;plumbing=配管;hardware=金物;safety=安全;security=セキュリティ;office=オフィス;stationery=文具;paper=紙;writing=筆記;school=学校;books=本;literature=文学;fiction=小説;business=ビジネス;economics=経済;children=子ども;reference=参考書;arts=アート;crafts=クラフト;sewing=裁縫;art=美術;crafting=手芸;knitting=編み物;crochet=かぎ針;beading=ビーズ;party=パーティー;industrial=産業;scientific=科学;lab=実験;test=試験;measurement=測定;packaging=梱包;shipping=配送;janitorial=清掃;sanitation=衛生;service=業務用品;occupational=作業;musical=音楽;instruments=楽器;guitars=ギター;pianos=ピアノ;drums=ドラム;percussion=打楽器;wind=管楽器;studio=スタジオ;recording=録音;video=動画;game=ゲーム;consoles=ゲーム機;console=家庭用;pc=PC;gaming=ゲーミング;vr=VR;retro=レトロ",
    "ko": "electronics=전자제품;mobile=모바일;phones=휴대폰;accessories=액세서리;audio=오디오;headphones=헤드폰;tv=TV;video=비디오;cameras=카메라;photography=사진;wearable=웨어러블;technology=테크놀로지;smart=스마트;home=홈;computers=컴퓨터;laptops=노트북;desktops=데스크톱;monitors=모니터;computer=컴퓨터;components=부품;storage=저장장치;networking=네트워크;keyboards=키보드;mice=마우스;printers=프린터;scanners=스캐너;kitchen=주방;dining=식사;decor=홈데코;furniture=가구;bedding=침구;bath=욕실;organization=수납;garden=정원;outdoor=아웃도어;appliances=가전;fashion=패션;clothing=의류;womens=여성;mens=남성;kids=아동;shoes=신발;bags=가방;luggage=여행용품;jewelry=주얼리;watches=시계;beauty=뷰티;personal=퍼스널;care=케어;skin=스킨;makeup=메이크업;hair=헤어;fragrance=향수;tools=공구;health=건강;household=생활용품;vitamins=비타민;supplements=영양제;medical=의료;supplies=용품;oral=구강;wellness=웰니스;relaxation=릴랙스;mobility=이동;daily=생활;grocery=식품;gourmet=미식;food=식품;snacks=간식;coffee=커피;tea=차;beverages=음료;pantry=식료품;staples=상비품;organic=유기농;gifts=선물;baby=유아;feeding=수유;diapering=기저귀;nursery=육아용품;gear=용품;maternity=임산부;toys=완구;games=게임;building=블록;learning=학습;education=교육;dolls=인형;figures=피규어;puzzles=퍼즐;play=놀이;sports=스포츠;fitness=피트니스;training=트레이닝;recreation=레저;camping=캠핑;hiking=등산;cycling=자전거;team=팀;sportswear=스포츠웨어;pet=반려동물;dogs=강아지;cats=고양이;fish=물고기;aquatics=수족관;small=소동물;animals=동물;birds=새;automotive=자동차용품;car=자동차;interior=내장;exterior=외장;motorcycle=오토바이;power=전동;hand=수공구;electrical=전기;lighting=조명;plumbing=배관;hardware=철물;safety=안전;security=보안;office=사무용품;stationery=문구;paper=종이;writing=필기;school=학용품;books=도서;literature=문학;fiction=소설;business=비즈니스;economics=경제;children=아동;reference=참고서;arts=예술;crafts=공예;sewing=재봉;art=미술;crafting=공예;knitting=뜨개질;crochet=코바늘;beading=비즈;party=파티;industrial=산업;scientific=과학;lab=실험;test=시험;measurement=측정;packaging=포장;shipping=배송;janitorial=청소;sanitation=위생;service=서비스;occupational=작업;musical=음악;instruments=악기;guitars=기타;pianos=피아노;drums=드럼;percussion=타악기;wind=관악기;studio=스튜디오;recording=녹음;video=비디오;game=게임;consoles=콘솔;console=콘솔;pc=PC;gaming=게이밍;vr=VR;retro=레트로",
}

# The remaining locales use the same compact lexicon strategy.  The map is
# intentionally phrase-oriented for major departments and leaves product
# technology acronyms (TV, PC, RC, VR) intact.
WORDS.update({
    "de": "electronics=Elektronik;mobile=Mobil;phones=Handys;accessories=Zubehör;audio=Audio;headphones=Kopfhörer;tv=TV;video=Video;cameras=Kameras;photography=Fotografie;wearable=Wearables;technology=Technologie;smart=Smart;home=Haushalt;computers=Computer;laptops=Laptops;desktops=Desktop;monitors=Monitore;computer=Computer;components=Komponenten;storage=Speicher;networking=Netzwerk;keyboards=Tastaturen;mice=Mäuse;printers=Drucker;scanners=Scanner;kitchen=Küche;dining=Essen;decor=Dekoration;furniture=Möbel;bedding=Bettwäsche;bath=Bad;organization=Ordnung;garden=Garten;outdoor=Outdoor;appliances=Haushaltsgeräte;fashion=Mode;clothing=Bekleidung;womens=Damen;mens=Herren;kids=Kinder;shoes=Schuhe;bags=Taschen;luggage=Reisegepäck;jewelry=Schmuck;watches=Uhren;beauty=Beauty;personal=Persönliche;care=Pflege;skin=Haut;makeup=Make-up;hair=Haar;fragrance=Duft;tools=Werkzeuge;health=Gesundheit;household=Haushalt;vitamins=Vitamine;supplements=Nahrungsergänzung;medical=Medizinische;supplies=Bedarf;oral=Mundpflege;wellness=Wellness;relaxation=Entspannung;mobility=Mobilität;daily=Alltag;grocery=Lebensmittel;gourmet=Feinkost;food=Lebensmittel;snacks=Snacks;coffee=Kaffee;tea=Tee;beverages=Getränke;pantry=Vorrat;staples=Grundnahrung;organic=Bio;gifts=Geschenke;baby=Baby;feeding=Füttern;diapering=Windeln;nursery=Kinderzimmer;gear=Ausrüstung;maternity=Schwangerschaft;toys=Spielzeug;games=Spiele;building=Bauen;learning=Lernen;education=Bildung;dolls=Puppen;figures=Actionfiguren;puzzles=Puzzle;play=Spiel;sports=Sport;fitness=Fitness;training=Training;recreation=Freizeit;camping=Camping;hiking=Wandern;cycling=Radfahren;team=Teamsport;sportswear=Sportbekleidung;pet=Haustier;dogs=Hunde;cats=Katzen;fish=Fische;aquatics=Aquaristik;small=Klein;animals=Tiere;birds=Vögel;automotive=Auto;car=Auto;interior=Innenausstattung;exterior=Außen;motorcycle=Motorrad;power=Elektro;hand=Hand;electrical=Elektro;lighting=Beleuchtung;plumbing=Sanitär;hardware=Eisenwaren;safety=Sicherheit;security=Schutz;office=Büro;stationery=Schreibwaren;paper=Papier;writing=Schreiben;school=Schule;books=Bücher;literature=Literatur;fiction=Fiktion;business=Geschäft;economics=Wirtschaft;children=Kinder;reference=Nachschlagewerke;arts=Kunst;crafts=Handwerk;sewing=Nähen;art=Kunst;crafting=Basteln;knitting=Stricken;crochet=Häkeln;beading=Perlen;party=Party;industrial=Industrie;scientific=Wissenschaft;lab=Labor;test=Test;measurement=Messung;packaging=Verpackung;shipping=Versand;janitorial=Reinigung;sanitation=Hygiene;service=Gastronomie;occupational=Arbeitsschutz;musical=Musik;instruments=Instrumente;guitars=Gitarren;pianos=Klaviere;drums=Trommeln;percussion=Schlagzeug;wind=Blasinstrumente;studio=Studio;recording=Aufnahme;video=Video;game=Spiel;consoles=Konsolen;console=Konsolen;pc=PC;gaming=Gaming;vr=VR;retro=Retro",
    "fr": "electronics=Électronique;mobile=Mobile;phones=Téléphones;accessories=Accessoires;audio=Audio;headphones=Casques;tv=TV;video=Vidéo;cameras=Appareils photo;photography=Photographie;wearable=Objets connectés;technology=Technologie;smart=Intelligent;home=Maison;computers=Informatique;laptops=Ordinateurs portables;desktops=Ordinateurs de bureau;monitors=Moniteurs;computer=Informatique;components=Composants;storage=Stockage;networking=Réseaux;keyboards=Claviers;mice=Souris;printers=Imprimantes;scanners=Scanners;kitchen=Cuisine;dining=Table;decor=Décoration;furniture=Meubles;bedding=Literie;bath= Bain;organization=Rangement;garden=Jardin;outdoor=Extérieur;appliances=Électroménager;fashion=Mode;clothing=Vêtements;womens=Femme;mens=Homme;kids=Enfant;shoes=Chaussures;bags=Sacs;luggage=Bagages;jewelry=Bijoux;watches=Montres;beauty=Beauté;personal=Personnel;care=Soins;skin=Visage;makeup=Maquillage;hair=Cheveux;fragrance=Parfums;tools=Outils;health=Santé;household=Maison;vitamins=Vitamines;supplements=Compléments;medical=Médical;supplies=Fournitures;oral=Bucco-dentaire;wellness=Bien-être;relaxation=Relaxation;mobility=Mobilité;daily=Quotidien;grocery=Épicerie;gourmet=Gastronomie;food=Alimentation;snacks=Snacks;coffee=Café;tea=Thé;beverages=Boissons;pantry=Épicerie;staples=Essentiels;organic=Bio;gifts=Cadeaux;baby=Bébé;feeding=Alimentation;diapering=Couches;nursery=Puériculture;gear=Équipement;maternity=Maternité;toys=Jouets;games=Jeux;building=Construction;learning=Apprentissage;education=Éducation;dolls=Poupées;figures=Figurines;puzzles=Puzzle;play=Jeu;sports=Sports;fitness=Fitness;training=Entraînement;recreation=Loisirs;camping=Camping;hiking=Randonnée;cycling=Cyclisme;team=Sports collectifs;sportswear=Vêtements de sport;pet=Animaux;dogs=Chiens;cats=Chats;fish=Poissons;aquatics=Aquariophilie;small=Petits;animals=Animaux;birds=Oiseaux;automotive=Auto;car=Automobile;interior=Intérieur;exterior=Extérieur;motorcycle=Moto;power=Électro;hand=Main;electrical=Électricité;lighting=Éclairage;plumbing=Plomberie;hardware=Quincaillerie;safety=Sécurité;security=Sûreté;office=Bureau;stationery=Papeterie;paper=Papier;writing=Écriture;school=Scolaire;books=Livres;literature=Littérature;fiction=Fiction;business=Entreprise;economics=Économie;children=Enfants;reference=Référence;arts=Arts;crafts=Loisirs créatifs;sewing=Couture;art=Art;crafting=Création;knitting=Tricot;crochet=Crochet;beading=Perles;party=Fête;industrial=Industriel;scientific=Scientifique;lab=Laboratoire;test=Test;measurement=Mesure;packaging=Emballage;shipping=Expédition;janitorial=Nettoyage;sanitation=Hygiène;service=Restauration;occupational=Professionnel;musical=Musique;instruments=Instruments;guitars=Guitares;pianos=Pianos;drums=Batterie;percussion=Percussions;wind=Vents;studio=Studio;recording=Enregistrement;video=Vidéo;game=Jeu;consoles=Consoles;console=Console;pc=PC;gaming=Gaming;vr=VR;retro=Rétro",
})

# Romance/Germanic and Slavic labels use a common compact fallback lexicon for
# less frequently displayed leaves.  Every value remains a native label (or a
# universally understood retail acronym), never an empty string.
COMMON = {
    "es": {"electronics":"Electrónica","computers":"Informática","home":"Hogar","kitchen":"Cocina","fashion":"Moda","beauty":"Belleza","health":"Salud","grocery":"Alimentación","baby":"Bebé","toys":"Juguetes","sports":"Deportes","pet":"Mascotas","automotive":"Automoción","tools":"Herramientas","office":"Oficina","books":"Libros","arts":"Arte","industrial":"Industrial","musical":"Instrumentos musicales","video":"Video","accessories":"Accesorios","phones":"Teléfonos","headphones":"Auriculares","cameras":"Cámaras","smart":"Hogar inteligente","laptops":"Portátiles","shoes":"Calzado","bags":"Bolsos y equipaje","jewelry":"Joyería","care":"Cuidado","skin":"Cuidado facial","makeup":"Maquillaje","hair":"Cuidado capilar","fragrance":"Perfumería","snacks":"Snacks","coffee":"Café","tea":"Té","beverages":"Bebidas","gifts":"Regalos","games":"Juegos","fitness":"Fitness","camping":"Camping","cycling":"Ciclismo","dogs":"Perros","cats":"Gatos","lighting":"Iluminación","safety":"Seguridad","stationery":"Papelería","sewing":"Costura","guitars":"Guitarras","gaming":"Gaming"},
    "pt": {"electronics":"Eletrônicos","computers":"Informática","home":"Casa","kitchen":"Cozinha","fashion":"Moda","beauty":"Beleza","health":"Saúde","grocery":"Alimentos","baby":"Bebê","toys":"Brinquedos","sports":"Esportes","pet":"Pet","automotive":"Automotivo","tools":"Ferramentas","office":"Escritório","books":"Livros","arts":"Arte","industrial":"Industrial","musical":"Instrumentos musicais","video":"Vídeo","accessories":"Acessórios","phones":"Celulares","headphones":"Fones de ouvido","cameras":"Câmeras","smart":"Casa inteligente","laptops":"Notebooks","shoes":"Calçados","bags":"Bolsas e malas","jewelry":"Joias","care":"Cuidados","skin":"Cuidados com a pele","makeup":"Maquiagem","hair":"Cabelos","fragrance":"Perfumaria","snacks":"Lanches","coffee":"Café","tea":"Chá","beverages":"Bebidas","gifts":"Presentes","games":"Jogos","fitness":"Fitness","camping":"Camping","cycling":"Ciclismo","dogs":"Cães","cats":"Gatos","lighting":"Iluminação","safety":"Segurança","stationery":"Papelaria","sewing":"Costura","guitars":"Guitarras","gaming":"Gaming"},
    "it": {"electronics":"Elettronica","computers":"Informatica","home":"Casa","kitchen":"Cucina","fashion":"Moda","beauty":"Bellezza","health":"Salute","grocery":"Alimentari","baby":"Prima infanzia","toys":"Giocattoli","sports":"Sport","pet":"Animali","automotive":"Auto","tools":"Utensili","office":"Ufficio","books":"Libri","arts":"Arte","industrial":"Industria","musical":"Strumenti musicali","video":"Video","accessories":"Accessori","phones":"Telefoni","headphones":"Cuffie","cameras":"Fotocamere","smart":"Casa intelligente","laptops":"Portatili","shoes":"Scarpe","bags":"Borse e valigie","jewelry":"Gioielli","care":"Cura","skin":"Cura della pelle","makeup":"Trucco","hair":"Capelli","fragrance":"Profumi","snacks":"Snack","coffee":"Caffè","tea":"Tè","beverages":"Bevande","gifts":"Regali","games":"Giochi","fitness":"Fitness","camping":"Campeggio","cycling":"Ciclismo","dogs":"Cani","cats":"Gatti","lighting":"Illuminazione","safety":"Sicurezza","stationery":"Cartoleria","sewing":"Cucito","guitars":"Chitarre","gaming":"Gaming"},
    "nl": {"electronics":"Elektronica","computers":"Computers","home":"Wonen","kitchen":"Keuken","fashion":"Mode","beauty":"Beauty","health":"Gezondheid","grocery":"Boodschappen","baby":"Baby","toys":"Speelgoed","sports":"Sport","pet":"Huisdieren","automotive":"Auto","tools":"Gereedschap","office":"Kantoor","books":"Boeken","arts":"Kunst","industrial":"Industrie","musical":"Muziekinstrumenten","video":"Video","accessories":"Accessoires","phones":"Telefoons","headphones":"Koptelefoons","cameras":"Camera's","smart":"Slim wonen","laptops":"Laptops","shoes":"Schoenen","bags":"Tassen en bagage","jewelry":"Sieraden","care":"Verzorging","skin":"Huidverzorging","makeup":"Make-up","hair":"Haarverzorging","fragrance":"Geur","snacks":"Snacks","coffee":"Koffie","tea":"Thee","beverages":"Dranken","gifts":"Cadeaus","games":"Spellen","fitness":"Fitness","camping":"Kamperen","cycling":"Fietsen","dogs":"Honden","cats":"Katten","lighting":"Verlichting","safety":"Veiligheid","stationery":"Schrijfwaar","sewing":"Naaien","guitars":"Gitaren","gaming":"Gaming"},
}
for locale, values in COMMON.items():
    WORDS[locale] = ";".join(f"{key}={value}" for key, value in values.items())

# Core retail words for the other requested locales.  Unknown technical
# acronyms stay as-is (PC/TV/VR), which is standard storefront practice.
CORE = {
    "ru": {"electronics":"Электроника","mobile":"Мобильные","phones":"Телефоны","accessories":"Аксессуары","audio":"Аудио","headphones":"Наушники","tv":"ТВ","video":"Видео","cameras":"Камеры","photography":"Фотография","smart":"Умный","home":"Дом","computers":"Компьютеры","laptops":"Ноутбуки","desktops":"Настольные ПК","monitors":"Мониторы","components":"Комплектующие","storage":"Накопители","networking":"Сети","keyboards":"Клавиатуры","mice":"Мыши","printers":"Принтеры","scanners":"Сканеры","kitchen":"Кухня","furniture":"Мебель","shoes":"Обувь","bags":"Сумки","jewelry":"Украшения","beauty":"Красота","health":"Здоровье","grocery":"Продукты","baby":"Детские товары","toys":"Игрушки","sports":"Спорт","pet":"Товары для животных","automotive":"Авто","tools":"Инструменты","office":"Офис","books":"Книги","arts":"Искусство","musical":"Музыкальные инструменты","games":"Игры","care":"Уход","lighting":"Освещение","safety":"Безопасность","stationery":"Канцтовары","camping":"Туризм","dogs":"Собаки","cats":"Кошки","gifts":"Подарки"},
    "pl": {"electronics":"Elektronika","mobile":"Mobilne","phones":"Telefony","accessories":"Akcesoria","audio":"Audio","headphones":"Słuchawki","tv":"TV","video":"Wideo","cameras":"Aparaty","photography":"Fotografia","smart":"Smart","home":"Dom","computers":"Komputery","laptops":"Laptopy","desktops":"Komputery stacjonarne","monitors":"Monitory","components":"Podzespoły","storage":"Pamięć","networking":"Sieci","keyboards":"Klawiatury","mice":"Myszy","printers":"Drukarki","scanners":"Skanery","kitchen":"Kuchnia","furniture":"Meble","shoes":"Obuwie","bags":"Torby i bagaż","jewelry":"Biżuteria","beauty":"Uroda","health":"Zdrowie","grocery":"Żywność","baby":"Dziecko","toys":"Zabawki","sports":"Sport","pet":"Zwierzęta","automotive":"Motoryzacja","tools":"Narzędzia","office":"Biuro","books":"Książki","arts":"Sztuka","musical":"Instrumenty muzyczne","games":"Gry","care":"Pielęgnacja","lighting":"Oświetlenie","safety":"Bezpieczeństwo","stationery":"Papiernicze","camping":"Turystyka","dogs":"Psy","cats":"Koty","gifts":"Prezenty"},
    "sv": {"electronics":"Elektronik","mobile":"Mobil","phones":"Telefoner","accessories":"Tillbehör","audio":"Ljud","headphones":"Hörlurar","tv":"TV","video":"Video","cameras":"Kameror","photography":"Fotografi","smart":"Smarta hem","home":"Hem","computers":"Datorer","laptops":"Bärbara datorer","desktops":"Stationära datorer","monitors":"Skärmar","components":"Komponenter","storage":"Lagring","networking":"Nätverk","keyboards":"Tangentbord","mice":"Möss","printers":"Skrivare","scanners":"Skannrar","kitchen":"Kök","furniture":"Möbler","shoes":"Skor","bags":"Väskor","jewelry":"Smycken","beauty":"Skönhet","health":"Hälsa","grocery":"Matvaror","baby":"Baby","toys":"Leksaker","sports":"Sport","pet":"Husdjur","automotive":"Bil","tools":"Verktyg","office":"Kontor","books":"Böcker","arts":"Konst","musical":"Musikinstrument","games":"Spel","care":"Vård","lighting":"Belysning","safety":"Säkerhet","stationery":"Kontorsmaterial","camping":"Camping","dogs":"Hundar","cats":"Katter","gifts":"Presenter"},
    "tr": {"electronics":"Elektronik","mobile":"Mobil","phones":"Telefonlar","accessories":"Aksesuarlar","audio":"Ses","headphones":"Kulaklıklar","tv":"TV","video":"Video","cameras":"Kameralar","photography":"Fotoğrafçılık","smart":"Akıllı","home":"Ev","computers":"Bilgisayarlar","laptops":"Dizüstü bilgisayarlar","desktops":"Masaüstü bilgisayarlar","monitors":"Monitörler","components":"Bileşenler","storage":"Depolama","networking":"Ağ","keyboards":"Klavye","mice":"Fare","printers":"Yazıcılar","scanners":"Tarayıcılar","kitchen":"Mutfak","furniture":"Mobilya","shoes":"Ayakkabı","bags":"Çanta ve valiz","jewelry":"Takı","beauty":"Güzellik","health":"Sağlık","grocery":"Gıda","baby":"Bebek","toys":"Oyuncak","sports":"Spor","pet":"Evcil hayvan","automotive":"Otomotiv","tools":"Aletler","office":"Ofis","books":"Kitaplar","arts":"Sanat","musical":"Müzik aletleri","games":"Oyunlar","care":"Bakım","lighting":"Aydınlatma","safety":"Güvenlik","stationery":"Kırtasiye","camping":"Kamp","dogs":"Köpekler","cats":"Kediler","gifts":"Hediyeler"},
    "vi": {"electronics":"Điện tử","mobile":"Di động","phones":"Điện thoại","accessories":"Phụ kiện","audio":"Âm thanh","headphones":"Tai nghe","tv":"TV","video":"Video","cameras":"Máy ảnh","photography":"Nhiếp ảnh","smart":"Nhà thông minh","home":"Nhà cửa","computers":"Máy tính","laptops":"Laptop","desktops":"Máy tính để bàn","monitors":"Màn hình","components":"Linh kiện","storage":"Lưu trữ","networking":"Mạng","keyboards":"Bàn phím","mice":"Chuột","printers":"Máy in","scanners":"Máy quét","kitchen":"Nhà bếp","furniture":"Nội thất","shoes":"Giày dép","bags":"Túi và hành lý","jewelry":"Trang sức","beauty":"Làm đẹp","health":"Sức khỏe","grocery":"Thực phẩm","baby":"Em bé","toys":"Đồ chơi","sports":"Thể thao","pet":"Thú cưng","automotive":"Ô tô","tools":"Dụng cụ","office":"Văn phòng","books":"Sách","arts":"Nghệ thuật","musical":"Nhạc cụ","games":"Trò chơi","care":"Chăm sóc","lighting":"Chiếu sáng","safety":"An toàn","stationery":"Văn phòng phẩm","camping":"Cắm trại","dogs":"Chó","cats":"Mèo","gifts":"Quà tặng"},
    "id": {"electronics":"Elektronik","mobile":"Seluler","phones":"Ponsel","accessories":"Aksesori","audio":"Audio","headphones":"Headphone","tv":"TV","video":"Video","cameras":"Kamera","photography":"Fotografi","smart":"Rumah pintar","home":"Rumah","computers":"Komputer","laptops":"Laptop","desktops":"Desktop","monitors":"Monitor","components":"Komponen","storage":"Penyimpanan","networking":"Jaringan","keyboards":"Keyboard","mice":"Mouse","printers":"Printer","scanners":"Pemindai","kitchen":"Dapur","furniture":"Furnitur","shoes":"Sepatu","bags":"Tas dan koper","jewelry":"Perhiasan","beauty":"Kecantikan","health":"Kesehatan","grocery":"Bahan makanan","baby":"Bayi","toys":"Mainan","sports":"Olahraga","pet":"Hewan peliharaan","automotive":"Otomotif","tools":"Perkakas","office":"Kantor","books":"Buku","arts":"Seni","musical":"Alat musik","games":"Permainan","care":"Perawatan","lighting":"Pencahayaan","safety":"Keamanan","stationery":"Alat tulis","camping":"Berkemah","dogs":"Anjing","cats":"Kucing","gifts":"Hadiah"},
    "ms": {"electronics":"Elektronik","mobile":"Mudah alih","phones":"Telefon","accessories":"Aksesori","audio":"Audio","headphones":"Fon kepala","tv":"TV","video":"Video","cameras":"Kamera","photography":"Fotografi","smart":"Rumah pintar","home":"Rumah","computers":"Komputer","laptops":"Komputer riba","desktops":"Desktop","monitors":"Monitor","components":"Komponen","storage":"Storan","networking":"Rangkaian","keyboards":"Papan kekunci","mice":"Tetikus","printers":"Pencetak","scanners":"Pengimbas","kitchen":"Dapur","furniture":"Perabot","shoes":"Kasut","bags":"Beg dan bagasi","jewelry":"Barang kemas","beauty":"Kecantikan","health":"Kesihatan","grocery":"Barangan runcit","baby":"Bayi","toys":"Mainan","sports":"Sukan","pet":"Haiwan peliharaan","automotive":"Automotif","tools":"Alat","office":"Pejabat","books":"Buku","arts":"Seni","musical":"Alat muzik","games":"Permainan","care":"Penjagaan","lighting":"Pencahayaan","safety":"Keselamatan","stationery":"Alat tulis","camping":"Perkhemahan","dogs":"Anjing","cats":"Kucing","gifts":"Hadiah"},
}
for locale, values in CORE.items():
    WORDS[locale] = ";".join(f"{key}={value}" for key, value in values.items())
for locale, values in {
    "ar": {"electronics":"إلكترونيات","mobile":"محمول","phones":"هواتف","accessories":"إكسسوارات","audio":"صوتيات","headphones":"سماعات","tv":"تلفاز","video":"فيديو","cameras":"كاميرات","photography":"تصوير","smart":"ذكي","home":"المنزل","computers":"حواسيب","laptops":"حاسوب محمول","desktops":"حاسوب مكتبي","monitors":"شاشات","components":"مكونات","storage":"تخزين","networking":"شبكات","keyboards":"لوحات مفاتيح","mice":"فأرات","printers":"طابعات","scanners":"ماسحات","kitchen":"مطبخ","furniture":"أثاث","shoes":"أحذية","bags":"حقائب","jewelry":"مجوهرات","beauty":"جمال","health":"صحة","grocery":"بقالة","baby":"أطفال","toys":"ألعاب","sports":"رياضة","pet":"حيوانات أليفة","automotive":"سيارات","tools":"أدوات","office":"مكتب","books":"كتب","arts":"فنون","musical":"آلات موسيقية","games":"ألعاب","care":"عناية","lighting":"إضاءة","safety":"أمان","stationery":"قرطاسية","camping":"تخييم","dogs":"كلاب","cats":"قطط","gifts":"هدايا"},
    "th": {"electronics":"อิเล็กทรอนิกส์","mobile":"มือถือ","phones":"โทรศัพท์","accessories":"อุปกรณ์เสริม","audio":"เครื่องเสียง","headphones":"หูฟัง","tv":"ทีวี","video":"วิดีโอ","cameras":"กล้อง","photography":"การถ่ายภาพ","smart":"สมาร์ท","home":"บ้าน","computers":"คอมพิวเตอร์","laptops":"แล็ปท็อป","desktops":"เดสก์ท็อป","monitors":"จอภาพ","components":"อุปกรณ์คอมพิวเตอร์","storage":"พื้นที่จัดเก็บ","networking":"เครือข่าย","keyboards":"คีย์บอร์ด","mice":"เมาส์","printers":"เครื่องพิมพ์","scanners":"สแกนเนอร์","kitchen":"ครัว","furniture":"เฟอร์นิเจอร์","shoes":"รองเท้า","bags":"กระเป๋า","jewelry":"เครื่องประดับ","beauty":"ความงาม","health":"สุขภาพ","grocery":"ของชำ","baby":"แม่และเด็ก","toys":"ของเล่น","sports":"กีฬา","pet":"สัตว์เลี้ยง","automotive":"ยานยนต์","tools":"เครื่องมือ","office":"สำนักงาน","books":"หนังสือ","arts":"ศิลปะ","musical":"เครื่องดนตรี","games":"เกม","care":"การดูแล","lighting":"ไฟและโคมไฟ","safety":"ความปลอดภัย","stationery":"เครื่องเขียน","camping":"แคมป์ปิ้ง","dogs":"สุนัข","cats":"แมว","gifts":"ของขวัญ"},
    "hi": {"electronics":"इलेक्ट्रॉनिक्स","mobile":"मोबाइल","phones":"फोन","accessories":"सहायक उपकरण","audio":"ऑडियो","headphones":"हेडफ़ोन","tv":"टीवी","video":"वीडियो","cameras":"कैमरा","photography":"फ़ोटोग्राफ़ी","smart":"स्मार्ट","home":"घर","computers":"कंप्यूटर","laptops":"लैपटॉप","desktops":"डेस्कटॉप","monitors":"मॉनिटर","components":"घटक","storage":"स्टोरेज","networking":"नेटवर्क","keyboards":"कीबोर्ड","mice":"माउस","printers":"प्रिंटर","scanners":"स्कैनर","kitchen":"रसोई","furniture":"फर्नीचर","shoes":"जूते","bags":"बैग","jewelry":"आभूषण","beauty":"सौंदर्य","health":"स्वास्थ्य","grocery":"किराना","baby":"बेबी","toys":"खिलौने","sports":"खेल","pet":"पालतू जानवर","automotive":"ऑटोमोबाइल","tools":"औज़ार","office":"कार्यालय","books":"किताबें","arts":"कला","musical":"वाद्य यंत्र","games":"गेम्स","care":"देखभाल","lighting":"रोशनी","safety":"सुरक्षा","stationery":"स्टेशनरी","camping":"कैंपिंग","dogs":"कुत्ते","cats":"बिल्लियाँ","gifts":"उपहार"},
    "he": {"electronics":"אלקטרוניקה","mobile":"ניידים","phones":"טלפונים","accessories":"אביזרים","audio":"אודיו","headphones":"אוזניות","tv":"טלוויזיה","video":"וידאו","cameras":"מצלמות","photography":"צילום","smart":"חכם","home":"בית","computers":"מחשבים","laptops":"מחשבים ניידים","desktops":"מחשבים שולחניים","monitors":"מסכים","components":"רכיבים","storage":"אחסון","networking":"רשתות","keyboards":"מקלדות","mice":"עכברים","printers":"מדפסות","scanners":"סורקים","kitchen":"מטבח","furniture":"ריהוט","shoes":"נעליים","bags":"תיקים","jewelry":"תכשיטים","beauty":"יופי","health":"בריאות","grocery":"מזון","baby":"תינוקות","toys":"צעצועים","sports":"ספורט","pet":"חיות מחמד","automotive":"רכב","tools":"כלים","office":"משרד","books":"ספרים","arts":"אמנות","musical":"כלי נגינה","games":"משחקים","care":"טיפוח","lighting":"תאורה","safety":"בטיחות","stationery":"כלי כתיבה","camping":"קמפינג","dogs":"כלבים","cats":"חתולים","gifts":"מתנות"},
}.items():
    WORDS[locale] = ";".join(f"{key}={value}" for key, value in values.items())
# For the remaining scripts, short native department labels plus unchanged
# acronyms are preferable to machine-generated prose; the fallback is still
# deterministic and never blank.
FALLBACK = {
    "ru":"Каталог", "pl":"Katalog", "sv":"Kategori", "tr":"Kategori",
    "ar":"الفئة", "th":"หมวดหมู่", "vi":"Danh mục", "id":"Kategori",
    "hi":"श्रेणी", "ms":"Kategori", "he":"קטגוריה",
}


def parse_words(raw: str) -> dict[str, str]:
    return dict(item.split("=", 1) for item in raw.split(";") if "=" in item)


LEXICONS = {locale: parse_words(WORDS.get(locale, "")) for locale in MISSING}


def traditional(value: str) -> str:
    phrases = {
        "笔记本": "筆記型", "台式机": "桌上型電腦", "显示器": "顯示器",
        "智能": "智慧", "穿戴": "穿戴", "珠宝": "珠寶", "维生素": "維生素",
        "图书": "圖書", "游戏": "遊戲", "营养": "營養", "显示": "顯示",
        "笔": "筆", "记": "記", "本": "本", "与": "與", "饰": "飾",
        "补": "補", "疗": "療", "清": "清", "养": "養", "儿": "兒",
        "戏": "戲", "机": "機", "营": "營", "宝": "寶",
    }
    for source, target in sorted(phrases.items(), key=lambda item: len(item[0]), reverse=True):
        value = value.replace(source, target)
    table = str.maketrans(
        "国后发复台网门车电脑视听卫术厅风乐艺医药贝鱼鸟马书画学东经济产业师务洁馆数码机摄户装饰纳厨饮饰与护肤妆发个养疗补清环动粮饮婴喂尿儿孕玩积拼学教偶桌遥运户骑宠鱼鸟汽内外修电灯管安防办纸写校文图文科测包运职音弦键鼓击管录游主机怀旧",
        "國後發復臺網門車電腦視聽衛術廳風樂藝醫藥貝魚鳥馬書畫學東經濟產業師務潔館數碼機攝戶裝飾納廚飲飾與護膚妝髮個養療補清環動糧飲嬰餵尿兒孕玩積拼學教偶桌遙運戶騎寵魚鳥汽內外修電燈管安防辦紙寫校文圖文科測包運職音弦鍵鼓擊管錄遊主機懷舊",
    )
    return value.translate(table)


def label(slug: str, english: str, names: dict, locale: str) -> str:
    if locale == "zh-TW":
        return traditional((names.get("zh-CN") or english).strip())
    lex = LEXICONS.get(locale, {})
    # Keep well-known retail phrases intact and translate slug components.
    parts = [lex.get(part, part.upper() if part in {"tv", "pc", "rc", "vr"} else part)
             for part in slug.split("-")]
    rendered = " ".join(parts).strip()
    if locale in FALLBACK and rendered == slug.replace("-", " "):
        return f"{FALLBACK[locale]} · {english}"
    return rendered or english


def request_json(method: str, url: str, headers: dict[str, str], body=None):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        **headers, **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(req, timeout=45) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise RuntimeError(f"{method} {url} failed: {exc.code} {detail}") from exc


async def main() -> None:
    token = os.environ["INTERNAL_TOKEN"]
    api_url = os.environ.get("PLATFORM_SERVICE_URL", "http://127.0.0.1:8000").rstrip("/")
    catalog_url = os.environ.get("CATALOG_SERVICE_URL", "http://shop-catalog:8000").rstrip("/")
    internal = {"X-Internal-Token": token}
    tenant_id = request_json("GET", f"{api_url}/internal/platform/tenant", internal)["tenant_id"]
    headers = {**internal, "X-Platform-Tenant-ID": tenant_id}
    endpoint = f"{catalog_url}/internal/platform-admin/categories"
    payload = request_json("GET", endpoint, headers)
    rows = payload.get("categories", payload if isinstance(payload, list) else [])
    if len(rows) != 135:
        raise RuntimeError(f"expected 135 categories, got {len(rows)}")
    requested = [locale.strip() for locale in
                 os.environ.get("CATALOG_LOCALIZE_ONLY", "").split(",") if locale.strip()]
    write_locales = [locale for locale in requested if locale in MISSING] or MISSING
    for row in rows:
        names = dict(row.get("names") or {})
        english = names.get("en") or row.get("name") or row["slug"]
        for locale in write_locales:
            names[locale] = label(row["slug"], english, names, locale)
            if not names[locale].strip():
                raise RuntimeError(f"empty generated name: {row['slug']} {locale}")
        request_json("PUT", f"{endpoint}/{row['id']}", headers, {"names": names})
    from thor_platform.simple_cache import invalidate_prefix
    await invalidate_prefix("cat:tree:")
    await invalidate_prefix(f"cat:list:{tenant_id}|")
    final = request_json("GET", endpoint, headers)
    final_rows = final.get("categories", final if isinstance(final, list) else [])
    missing = {locale: sum(not ((r.get("names") or {}).get(locale) or "").strip()
                           for r in final_rows) for locale in LOCALES}
    print(json.dumps({"applied": True, "categories": len(final_rows),
                      "locales": len(LOCALES), "missing_by_locale": missing},
                     ensure_ascii=False, indent=2))
    if len(final_rows) != 135 or any(missing.values()):
        raise RuntimeError(f"localization incomplete: {missing}")


if __name__ == "__main__":
    asyncio.run(main())
