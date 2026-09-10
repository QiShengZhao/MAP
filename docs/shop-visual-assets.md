# Shop visual assets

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
