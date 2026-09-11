import { useMemo } from "react";
import { platformCommerceApi } from "@shop/shared";
import { useCommerceAuth } from "./commerceAuth";

export function usePlatformCommerce() {
  const { api } = useCommerceAuth();
  return useMemo(() => platformCommerceApi(api), [api]);
}
