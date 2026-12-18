import {
  Baby, BookOpen, Car, ChefHat, Dumbbell, Gamepad2,
  HeartPulse, Headphones, Laptop, LayoutGrid, Music, Palette, PawPrint, PenLine,
  Shirt, ShoppingBasket, Sparkles, ToyBrick, Wrench, type LucideIcon,
} from "lucide-react";
import type { Category } from "@/api/types";

const departmentIcons: Record<string, LucideIcon> = {
  electronics: Headphones, computers: Laptop, "home-kitchen": ChefHat, fashion: Shirt,
  "beauty-personal-care": Sparkles, "health-household": HeartPulse, "grocery-gourmet": ShoppingBasket,
  baby: Baby, "toys-games": ToyBrick, "sports-outdoors": Dumbbell, "pet-supplies": PawPrint,
  automotive: Car, "tools-home-improvement": Wrench, "office-products": PenLine, books: BookOpen,
  "arts-crafts-sewing": Palette, "industrial-scientific": Wrench, "musical-instruments": Music,
  "video-games": Gamepad2,
};

export function DepartmentIcon({ category }: { category: Category }) {
  const slug = category.slug || category.id;
  const Icon = Object.prototype.hasOwnProperty.call(departmentIcons, slug) ? departmentIcons[slug] : LayoutGrid;
  return <Icon size={21} aria-hidden />;
}
