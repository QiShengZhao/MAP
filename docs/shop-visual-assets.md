# Shop visual assets

## Self-operated brand collection v1 (2026-09-12)

- Purpose: nine generated editorial hero artworks underpin 21 pre-authored self-operated storefront profiles. Each profile has a distinct name, voice, palette, composition and theme assignment; assets are decorative and never represent product availability, price, rating, merchant provenance, or delivery terms.
- Generator: built-in imagegen, generated during this development session and copied into the versioned Shopfront public bundle.
- Web delivery: `marketplace-atelier-v5.png` for the marketplace home; `self-atelier-v3.png`, `self-ritual-v3.png`, `self-travel-v3.png`, `self-pantry-v3.png`, `self-maker-v3.png`, `self-garden-v3.png`, `self-tech-v3.png`, `self-outdoor-v3.png`, and `self-fashion-v3.png` for the self-operated profile mastheads. These names supersede the first delivery names because a failed candidate response had been cached as HTML at the original URLs.
- Binding: `src/storefront/self-operated-brands.tsx` maps 21 approved self-operated slug slots (`self-01` through `self-21`, with platform aliases) to visual profiles. Unknown and third-party shop slugs are not themed by this registry.
- Accessibility: all generated imagery is decorative with empty alt text; the shop name, narrative, item count and navigation remain live HTML.
- Review: no generated artwork contains readable logos, prices, discount claims, product identifiers, stock figures or watermarks. It must never be represented as actual catalog photography.

## Product image unavailable v1 (2026-09-12)

- Purpose: an honest visual fallback for catalog products whose merchant has not supplied an image, or whose real image request fails. It is not a product photograph, SKU, brand, price, inventory, certification or fulfillment claim.
- Generator: built-in imagegen; source was supplied from the current development session and copied into the versioned Shopfront asset bundle.
- Original: `MAPstore/webfront/apps/shopfront/public/images/marketplace/product-image-unavailable-v1.png`, 1254 x 1254.
- Web delivery: 320/640/960 AVIF responsive derivatives in the same versioned directory; the PNG remains the format fallback.
- Consumers: shared `Img` product fallback used by `/store/shop`, merchant store pages, search result cards and PDP gallery/thumbnail states. Real product URLs remain authoritative when available.
- Accessibility: the abstract artwork is decorative; the surrounding image role preserves the product alt/name and the visible localized status text `Merchant has not provided a product image` / `商家暂未提供商品图片`. If the fallback asset itself fails, the component stops after one failure and keeps the text state.
- Review: neutral abstract still life with no merchandise, text, logos, prices, discounts, stock, geographic or delivery claims. It must never be presented as a real product image.
- Prompt record: the exact source prompt was not included with the supplied file; the ledger records this honestly as a brief-source prompt and records the intended role above rather than inventing prompt text.

## Global marketplace v2 (2026-09-11)

- Purpose: production homepage and optional storefront decorative marketing hero for MAP's general cross-border multi-merchant marketplace. It is not a product listing, price, inventory claim, brand endorsement or shipping promise.
- Generator: built-in imagegen, generated during this development session rather than substituted with CSS or a placeholder.
- Original: `docs/assets/shop/global-marketplace-v2.png`.
- Web delivery: `MAPstore/webfront/apps/shopfront/public/images/marketplace/global-marketplace-v2.jpg`; 1672 x 941, plus 640/1280/1672 AVIF derivatives.
- Consumers: Shopfront homepage and ERP desktop storefront artwork picker; the Shopfront remains responsive at desktop and mobile widths.
- Accessibility: decorative image with empty alt; all copy and actions remain localized HTML.
- Review: inspected output contains a varied unbranded retail assortment and global-travel visual cues. It contains no text, logos, prices, discounts, stock claims or watermarks. Generated objects are decorative and are never bound to catalog SKUs.

Generation prompt (built-in tool):

```text
Use case: ads-marketing. Asset type: responsive homepage hero for a general cross-border multi-merchant marketplace. Create a premium editorial still life that communicates global discovery and trustworthy independent merchants without resembling a single-category boutique. Use a warm limestone tabletop, subtle route/map paper shapes, and an unbranded assortment spanning a travel pouch, ceramic cup, folded textile, small skincare bottle, wireless headphones case and packaged pantry item. High-end natural product photography with realistic scale, tactile materials and soft directional morning light. Very wide 16:9 landscape; leave the left 40 percent calm for live HTML copy and place the assortment center-right with a safe mobile crop. Palette: sand, chalk, muted teal, tomato-red accents and warm amber; no purple bias. No people, text, letters, logos, trademarks, watermarks, UI, discount labels or currency symbols.
```

## Global discovery v1 (2026-09-10)

- Purpose: decorative artwork in the compact marketplace discovery header. It is not a product image, carrier endorsement or shipping service promise.
- Generator: built-in imagegen, successfully generated during the development session.
- Original: `docs/assets/shop/global-discovery-v1.png` (kept outside the public bundle).
- Web delivery: `MAPstore/webfront/apps/shopfront/public/images/marketplace/global-discovery-v1.jpg`, JPEG quality 82; 1916 x 821.
- Consumer: `MAPstore/webfront/apps/shopfront/src/components/home.tsx`.
- Accessibility: decorative image with empty alt; all heading and navigation text remains HTML and uses existing locale keys.
- Crop: centered at 55% vertical on desktop; 62% horizontal on mobile with a contrast backing for text. The decorative background mirrors for RTL; text does not.
- Review: generated image inspected; depicts a paper globe, routes and parcels. No catalog goods, prices or stock values are generated. Browser layout acceptance is recorded separately from asset generation.

Generation prompt:

```text
Use case: ads-marketing. Asset type: compact wide editorial background for MAP cross-border general retail marketplace discovery banner. Create a refined tactile paper-art world of connected destinations: layered ivory paper terrain and rounded architectural shipping routes, folded cobalt blue ribbon weaving through warm white platforms and a few unmarked kraft shipping parcels, subtle realistic paper grain and soft natural studio shadows. Palette matches existing MAP: warm off-white, deep navy #102654, cobalt #1f54d1, restrained apricot accent. Landscape panoramic composition; cluster artwork in right 55 percent, keep left 45 percent calm warm white for HTML navigation copy. This is a decorative illustration about global shopping, not a product for sale. No actual retail products, no flags, no location labels, no text, no logos, no discount numbers, no trust badges, no watermarks, no UI. High-quality art-directed paper sculpture, crisp yet inviting. Designed to crop well to short desktop banner and narrow mobile card.
```

## Crafted parcel v1 (2026-09-10)

- Purpose: optional merchant hero decoration, not product photography or a delivery promise.
- Generator: built-in imagegen; original output inspected before integration.
- Original: `docs/assets/shop/crafted-parcel-v1.png`.
- Web delivery: `MAPstore/webfront/apps/shopfront/public/images/marketplace/crafted-parcel-v1.jpg`, JPEG quality 82.
- Editor preview: `MAPstore/webfront/apps/erp/src/storefront/artwork/crafted-parcel-v1.jpg`, bundled through `artwork-library.ts`.
- Consumer: optional hero artwork picker, which also offers global-discovery-v1. Selecting an asset edits only the merchant draft and does not publish.
- Visual review: unmarked kraft parcel, blue/orange paper ribbons, warm sculptural background; no retail goods, prices, badges, geographic claims or baked-in text.
- Assets remain in the repository; generated source is not referenced from Codex private storage by product code.

Generation prompt (built-in tool):

```text
Use case: ads-marketing. Asset type: an optional decorative hero illustration for a general cross-border retail merchant storefront, not a product photograph. Create a refined editorial still life of an open unmarked warm kraft parcel with sculptural flowing cobalt and terracotta paper ribbons suggesting connections and careful delivery, pale ivory layered paper surfaces and softly translucent blue glass arches. Sophisticated tactile material detail, warm natural side light, restrained deep navy shadows, spacious calm composition. Landscape 8:5, central subject within the central 60 percent so both desktop landscape and mobile crops work. The artwork occupies a picture pane next to separate HTML copy, so no empty text box is required. No text, no letters, no numbers, no logos, no flags, no merchandise, no price labels, no discount badges, no map borders or promised destinations, no watermark, no UI. Visually distinctive high-quality crafted paper sculpture; warm white, cobalt blue and a small burnt-orange accent. Generate a finished image, not code.
```
