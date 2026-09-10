import { Link, useSearchParams } from "react-router-dom";
import { WorkspaceTabs } from "../components/WorkspaceTabs";
import { SaleReviewQueue } from "../components/SaleReviewQueue";
import { ListingPage } from "./ListingPage";
import { MigrationPage } from "./MigrationPage";
import { CollectionPage } from "./CollectionPage";
import { InventoryIntegrityPage } from "./InventoryIntegrityPage";
import { ProductsPage } from "./ProductsPage";
import { InventoryPage } from "./InventoryPage";
import { CommerceCategoriesPage } from "./CommerceCategoriesPage";
export function StockPage() {
  const [params] = useSearchParams();
  return <div className="space-y-4">{params.get("from") === "legacy-self-products" && <p className="rounded-lg border border-border bg-panel p-4 text-sm">自营商品已合并到商品中心。这里操作当前工作空间的商品；管理自营店请登录独立的自营账号。<Link className="ml-2 text-accent underline" to="/settings?section=workspace">账号设置</Link></p>}<WorkspaceTabs tabs={[
    { key: "products", label: "商品与 SKU", content: <ProductsPage /> },
    { key: "inventory", label: "库存管理", content: <InventoryPage /> },
    { key: "listing", content: <ListingPage /> },
    { key: "migration", content: <MigrationPage /> },
    { key: "collection", content: <CollectionPage /> },
    { key: "integrity", content: <InventoryIntegrityPage /> },
    { key: "review", platformOnly: true, content: <SaleReviewQueue /> },
    { key: "categories", label: "商城公共分类", platformOnly: true, content: <CommerceCategoriesPage /> },
  ]} /></div>;
}
