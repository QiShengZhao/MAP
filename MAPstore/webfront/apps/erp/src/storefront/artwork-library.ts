export const STOREFRONT_ARTWORK = [
  {
    id: "global-marketplace-v2", title: "全球好物", description: "多品类真实质感陈列，适合综合型跨境店铺。",
    src: "/store/images/marketplace/global-marketplace-v2.jpg",
    preview: new URL("./artwork/global-marketplace-v2-640.avif", import.meta.url).href,
  },
  {
    id: "global-discovery-v1", title: "环球探索", description: "纸艺地球与连接路线，适合综合店铺。",
    src: "/store/images/marketplace/global-discovery-v1.jpg",
    preview: new URL("./artwork/global-discovery-v1-640.avif", import.meta.url).href,
  },
  {
    id: "crafted-parcel-v1", title: "匠心包装", description: "暖色纸盒与蓝色纸带，适合品牌主视觉。",
    src: "/store/images/marketplace/crafted-parcel-v1.jpg",
    preview: new URL("./artwork/crafted-parcel-v1-640.avif", import.meta.url).href,
  },
] as const;
