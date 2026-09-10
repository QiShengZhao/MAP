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
