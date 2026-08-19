import preset from "../../../../webfront/packages/shared/tailwind-preset.cjs";

/**
 * ERP 专属覆盖：在共享暗色预设之上，覆写为 Apple 浅色设计 token。
 * 仅影响 ERP 应用，不影响 client / console。
 */
/** @type {import('tailwindcss').Config} */
export default {
  presets: [preset],
  content: [
    "./index.html",
    "./src/**/*.{ts,tsx}",
    "../../../../webfront/packages/shared/src/**/*.{ts,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        bg: "#f5f5f7",
        panel: "#ffffff",
        surface: "#f5f5f7", // hover / 选中态
        border: "#e5e5ea",
        text: "#1d1d1f",
        dim: "#6e6e73",
        accent: "#007aff",
        ok: "#34c759",
        warn: "#ff9f0a",
        err: "#ff3b30",
        purple: "#af52de",
        bluegrey: "#8e8e93",
      },
      boxShadow: {
        // iOS 输入框聚焦外发光
        focus: "0 0 0 4px rgba(0, 125, 250, 0.15)",
      },
      keyframes: {
        "slide-in-right": {
          from: { transform: "translateX(100%)" },
          to: { transform: "translateX(0)" },
        },
        "fade-in": {
          from: { opacity: "0" },
          to: { opacity: "1" },
        },
      },
      animation: {
        "slide-in-right": "slide-in-right 0.28s cubic-bezier(0.22, 1, 0.36, 1)",
        "fade-in": "fade-in 0.2s ease",
      },
    },
  },
};
