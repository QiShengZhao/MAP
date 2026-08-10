import { createContext, useContext, useState, type ReactNode } from "react";

interface UIValue {
  cartOpen: boolean;
  setCartOpen: (b: boolean) => void;
  openCart: () => void;
}

const UICtx = createContext<UIValue | null>(null);

export function UIProvider({ children }: { children: ReactNode }) {
  const [cartOpen, setCartOpen] = useState(false);
  const openCart = () => setCartOpen(true);
  return <UICtx.Provider value={{ cartOpen, setCartOpen, openCart }}>{children}</UICtx.Provider>;
}

export function useUI() {
  const ctx = useContext(UICtx);
  if (!ctx) throw new Error("useUI must be used within UIProvider");
  return ctx;
}
