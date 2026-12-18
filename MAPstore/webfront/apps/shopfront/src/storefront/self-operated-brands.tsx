import type { CSSProperties } from "react";
import { Link } from "react-router-dom";
import { useI18n } from "@/i18n";

type BrandSeed = {
  name: string;
  art: "atelier" | "ritual" | "travel" | "pantry" | "maker" | "garden" | "tech" | "outdoor" | "fashion";
  canvas: string;
  ink: string;
  accent: string;
  accentSoft: string;
  position: string;
};

export type SelfOperatedBrand = BrandSeed & { id: string; copyKey: string; aliases: string[] };

const seeds: BrandSeed[] = [
  { name: "Hearth & Form", art: "atelier", canvas: "#f2eadf", ink: "#352518", accent: "#8c3b2c", accentSoft: "#d8b49d", position: "72% center" },
  { name: "Luma Ritual", art: "ritual", canvas: "#eef1e7", ink: "#21392f", accent: "#4d7b5f", accentSoft: "#b8cbb8", position: "28% center" },
  { name: "Field Carry", art: "travel", canvas: "#e8dfd0", ink: "#30261f", accent: "#9a422e", accentSoft: "#d7b79c", position: "76% center" },
  { name: "Open Table", art: "pantry", canvas: "#fff1ca", ink: "#273b4c", accent: "#d4572a", accentSoft: "#f2c968", position: "24% center" },
  { name: "Grainline", art: "fashion", canvas: "#eee5d6", ink: "#40362b", accent: "#66734a", accentSoft: "#c8c79d", position: "72% center" },
  { name: "Morrow Supply", art: "tech", canvas: "#e7edf0", ink: "#1e3440", accent: "#285d76", accentSoft: "#aec9d5", position: "76% center" },
  { name: "Nectar Room", art: "ritual", canvas: "#f7ebe3", ink: "#4d3229", accent: "#bd6d4d", accentSoft: "#edc3ad", position: "28% center" },
  { name: "Cedar & Coal", art: "garden", canvas: "#e8e2d1", ink: "#242b23", accent: "#5a6246", accentSoft: "#b9b897", position: "72% center" },
  { name: "Sidewalk Studio", art: "maker", canvas: "#e6ebf4", ink: "#182942", accent: "#315c9b", accentSoft: "#acc1e4", position: "76% center" },
  { name: "Sundial Pantry", art: "pantry", canvas: "#fff0c8", ink: "#3d3629", accent: "#b64c28", accentSoft: "#f0c75f", position: "24% center" },
  { name: "Cloud Room", art: "ritual", canvas: "#e9f0f0", ink: "#2b4344", accent: "#548485", accentSoft: "#b5d2d0", position: "28% center" },
  { name: "Common Thread", art: "fashion", canvas: "#f2e8de", ink: "#3b2925", accent: "#934834", accentSoft: "#d8aa92", position: "72% center" },
  { name: "Wayfinder", art: "outdoor", canvas: "#e6e7d9", ink: "#26372e", accent: "#557150", accentSoft: "#bad0a8", position: "76% center" },
  { name: "Golden Hour", art: "pantry", canvas: "#fff1d7", ink: "#4a3023", accent: "#d4662f", accentSoft: "#f5c27b", position: "24% center" },
  { name: "Moss & Mineral", art: "garden", canvas: "#e8ede1", ink: "#294131", accent: "#58744d", accentSoft: "#bdceb0", position: "28% center" },
  { name: "Archive Objects", art: "atelier", canvas: "#eee5d7", ink: "#272522", accent: "#6c4b38", accentSoft: "#cbb19c", position: "72% center" },
  { name: "Brim", art: "tech", canvas: "#ece6da", ink: "#292b31", accent: "#3d5d89", accentSoft: "#b5c6df", position: "76% center" },
  { name: "Little Season", art: "maker", canvas: "#fff2c9", ink: "#323c3d", accent: "#bd4935", accentSoft: "#f1c96b", position: "24% center" },
  { name: "Stillwater", art: "ritual", canvas: "#e5eff0", ink: "#264246", accent: "#427a7e", accentSoft: "#acd1d0", position: "28% center" },
  { name: "North Window", art: "garden", canvas: "#ece6da", ink: "#283038", accent: "#4f6475", accentSoft: "#b9c7d0", position: "72% center" },
  { name: "Daymark", art: "outdoor", canvas: "#e9e9e2", ink: "#28322d", accent: "#6b7350", accentSoft: "#c7cba9", position: "76% center" },
];

export const SELF_OPERATED_BRANDS: SelfOperatedBrand[] = seeds.map((seed, index) => {
  const number = String(index + 1).padStart(2, "0");
  return {
    ...seed,
    copyKey: `brand.${number}`,
    id: `self-operated-${number}`,
    aliases: [
      `self-${number}`,
      `platform-${number}`,
      `platform-store-${number}`,
      `self-operated-${number}`,
      ...(index === 0 ? ["platform"] : []),
    ],
  };
});

export function resolveSelfOperatedBrand(slug: string) {
  const normalised = slug.trim().toLowerCase();
  return SELF_OPERATED_BRANDS.find((brand) => brand.aliases.includes(normalised));
}

const ART: Record<SelfOperatedBrand["art"], string> = {
  atelier: `${import.meta.env.BASE_URL}images/marketplace/self-atelier-v3.png`,
  ritual: `${import.meta.env.BASE_URL}images/marketplace/self-ritual-v3.png`,
  travel: `${import.meta.env.BASE_URL}images/marketplace/self-travel-v3.png`,
  pantry: `${import.meta.env.BASE_URL}images/marketplace/self-pantry-v3.png`,
  maker: `${import.meta.env.BASE_URL}images/marketplace/self-maker-v3.png`,
  garden: `${import.meta.env.BASE_URL}images/marketplace/self-garden-v3.png`,
  tech: `${import.meta.env.BASE_URL}images/marketplace/self-tech-v3.png`,
  outdoor: `${import.meta.env.BASE_URL}images/marketplace/self-outdoor-v3.png`,
  fashion: `${import.meta.env.BASE_URL}images/marketplace/self-fashion-v3.png`,
};

export function SelfOperatedBrandMasthead({ brand, count }: { brand: SelfOperatedBrand; count: number }) {
  const { t, lang } = useI18n();
  const style = {
    "--self-canvas": brand.canvas,
    "--self-ink": brand.ink,
    "--self-accent": brand.accent,
    "--self-accent-soft": brand.accentSoft,
    "--self-art-position": brand.position,
  } as CSSProperties;
  return <section className="self-store-masthead" data-self-brand={brand.id} style={style}>
    <img className="self-store-masthead-art" src={ART[brand.art]} alt="" aria-hidden="true" />
    <div className="self-store-masthead-copy">
      <Link to="/shops" className="self-store-back">{t("market.merchants")} <span aria-hidden="true">↗</span></Link>
      <p>{t(`${brand.copyKey}.eyebrow`)}</p>
      <h1 lang="en" dir="ltr">{brand.name}</h1>
      <h2>{t(`${brand.copyKey}.title`)}</h2>
      <span>{t(`${brand.copyKey}.description`)}</span>
      <div className="self-store-masthead-meta">
        <b>{t("merchant.platformCollection")}</b><i aria-hidden="true">·</i>
        <em>{t("shop.productCount", { n: count.toLocaleString(lang) })}</em>
      </div>
    </div>
  </section>;
}
