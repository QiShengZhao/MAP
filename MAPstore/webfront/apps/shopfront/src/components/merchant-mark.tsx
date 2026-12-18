import { useState } from "react";
import { Package, Store } from "lucide-react";

/** Always rendered beside the actual store or product name. */
export function MerchantMark({ src, product = false }: { src?: string; product?: boolean }) {
  const [failed, setFailed] = useState<string>();
  const Icon = product ? Package : Store;
  return <span className={product ? "merchant-item-mark" : "merchant-brand-mark"} aria-hidden="true">
    {src && src !== failed
      ? <img src={src} alt="" loading="lazy" decoding="async" onError={() => setFailed(src)} />
      : <Icon size={product ? 22 : 26} strokeWidth={1.7} />}
  </span>;
}
