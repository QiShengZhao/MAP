import { STOREFRONT_ARTWORK } from "./artwork-library";

export function StorefrontArtworkPicker({ value, onSelect }: {
  value: unknown; onSelect: (url: string) => void;
}) {
  return <section aria-label="装饰插画素材" className="mt-5 space-y-3 border-t border-border pt-4">
    <h3 className="text-sm font-semibold">装饰插画素材</h3>
    <p className="text-xs leading-5 text-dim">AI 生成装饰插画，非商品实拍。选择后写入当前草稿，不会自动发布。</p>
    <div className="grid grid-cols-2 gap-2">
      {STOREFRONT_ARTWORK.map(asset => <button key={asset.id} type="button"
        aria-pressed={value === asset.src} aria-label={`使用${asset.title}插画`}
        onClick={() => onSelect(asset.src)}
        className={`overflow-hidden rounded-lg border text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 ${value === asset.src ? "border-accent bg-surface" : "border-border bg-panel"}`}>
        <img src={asset.preview} alt="" width={160} height={100} loading="lazy" className="aspect-[8/5] w-full object-cover" />
        <span className="block p-2 text-xs"><strong className="block">{asset.title}</strong><span className="mt-1 block leading-4 text-dim">{asset.description}</span></span>
      </button>)}
    </div>
  </section>;
}
