/**
 * 共享 Tailwind 预设 —— 从既有 console.css 迁移的暗色设计 token。
 * client 与 console 两个应用共用，保证视觉语言一致。
 */
module.exports = {
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        bg: "#0f1117",
        panel: "#171a23",
        surface: "#1d2230", // hover / 选中态
        border: "#262b38",
        text: "#e2e6ef",
        dim: "#8b93a7",
        accent: "#5b8cff",
        ok: "#3fb96f",
        warn: "#e6a23c",
        err: "#e35d6a",
        purple: "#a06cf5",
        bluegrey: "#6b7a99",
      },
      fontFamily: {
        sans: ["ui-sans-serif", "system-ui", "-apple-system", "Segoe UI", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
      borderRadius: {
        DEFAULT: "8px",
      },
      keyframes: {
        blink: { "50%": { opacity: "0" } },
      },
      animation: {
        blink: "blink 1s infinite",
      },
    },
  },
  plugins: [],
};
