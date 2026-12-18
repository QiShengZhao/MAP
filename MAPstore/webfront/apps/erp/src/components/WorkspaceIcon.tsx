import {
  ChartNoAxesCombined, ClipboardList, Headset, LayoutDashboard, Megaphone, Monitor,
  Package, PanelsTopLeft, ShoppingBasket, Store, TriangleAlert, Truck, Wrench, type LucideIcon,
} from "lucide-react";

const icons: Record<string, LucideIcon> = {
  "/": LayoutDashboard, "/exceptions": TriangleAlert, "/stock": Package,
  "/sourcing": ShoppingBasket, "/orders": ClipboardList, "/logistics": Truck,
  "/customers": Headset, "/marketing": Megaphone, "/store": Store,
  "/screen": Monitor, "/stats": ChartNoAxesCombined, "/tools": Wrench,
};

export function WorkspaceIcon({ route }: { route: string }) {
  const Icon = icons[route.split("?")[0]] ?? PanelsTopLeft;
  return <Icon size={18} strokeWidth={1.8} aria-hidden="true" className="shrink-0" />;
}
