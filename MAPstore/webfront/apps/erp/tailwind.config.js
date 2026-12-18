import preset from "../../packages/shared/tailwind-preset.cjs";

// Theme overrides stay within the Commerce desktop workspace.
/** @type {import('tailwindcss').Config} */
export default {
  presets: [preset],
  content: [
    "./index.html",
    "./src/**/*.{ts,tsx}",
    "../../packages/shared/src/**/*.{ts,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        bg: "#f4f6fa",
        panel: "#ffffff",
        surface: "#f4f6fa", // hover / 选中态
        border: "#dfe5ee",
        text: "#17243a",
        dim: "#596a82",
        accent: "#245be5",
        ok: "#087757",
        warn: "#995000",
        err: "#c12b3c",
        purple: "#7350cc",
        bluegrey: "#64748b",
      },
      boxShadow: {
        sm: "0 1px 3px rgba(23, 36, 58, 0.045)",
        focus: "0 0 0 4px rgba(36, 91, 229, 0.15)",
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
