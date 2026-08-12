/**
 * 青花瓷亮色设计 token —— 与 shopfront（webfront/apps/shopfront）一致。
 * 另含旧暗色 preset 的语义别名映射到亮色值，client 现有类名可直接亮色化。
 * console 仍使用 tailwind-preset.cjs（暗色），互不影响。
 */
module.exports = {
  darkMode: "media",
  theme: {
    extend: {
      colors: {
        // 青花瓷 · 釉白底
        porcelain: {
          DEFAULT: "#FBF9F3",
          50: "#FFFFFF",
          100: "#F4F1E9",
          200: "#EAE4D6",
        },
        // 墨字
        ink: {
          DEFAULT: "#1C2A3A",
          soft: "#34465A",
          dim: "#5B6878",
          faint: "#8A93A0",
        },
        // 青花钴蓝
        cobalt: {
          50: "#EAF0F8",
          100: "#DCE6F2",
          200: "#BCD0E8",
          300: "#8FB0DC",
          400: "#5E83BE",
          500: "#2E5C9E",
          600: "#234B8C",
          700: "#1B3F73",
          800: "#14346B",
          900: "#0E2747",
        },
        line: "#E2E6EC",
        jade: "#3F7D6E",
        err: "#C0392B",
        // ── 旧语义别名 → 亮色映射（兼容 client 现有类名）──
        bg: "#FBF9F3",        // 页面底色 = porcelain
        panel: "#FFFFFF",     // 卡片/面板 = 白
        surface: "#F4F1E9",   // hover/选中 = porcelain-100
        border: "#E2E6EC",    // 边框 = line
        text: "#1C2A3A",      // 正文 = ink
        dim: "#5B6878",       // 次要 = ink-dim
        accent: "#2E5C9E",    // 主色 = cobalt-500
        ok: "#3F7D6E",        // 成功 = jade
        warn: "#E6A23C",
        purple: "#A06CF5",
        bluegrey: "#6B7A99",
      },
      fontFamily: {
        serif: ['"Noto Serif SC"', '"Songti SC"', "Georgia", "serif"],
        sans: ['"Noto Sans SC"', "Inter", "system-ui", "sans-serif"],
      },
      borderRadius: {
        xl: "1rem",
        "2xl": "1.25rem",
        "3xl": "1.75rem",
      },
      boxShadow: {
        soft: "0 8px 30px rgba(20,52,107,0.08)",
        card: "0 4px 18px rgba(20,52,107,0.06)",
        lift: "0 14px 44px rgba(20,52,107,0.14)",
      },
      keyframes: {
        fadeIn: { "0%": { opacity: "0", transform: "translateY(8px)" }, "100%": { opacity: "1", transform: "translateY(0)" } },
        slideUp: { "0%": { opacity: "0", transform: "translateY(16px)" }, "100%": { opacity: "1", transform: "translateY(0)" } },
        blink: { "50%": { opacity: "0" } },
      },
      animation: {
        fadeIn: "fadeIn .5s ease both",
        slideUp: "slideUp .6s ease both",
        blink: "blink 1s infinite",
      },
    },
  },
  plugins: [],
};
