/** @type {import('tailwindcss').Config} */
export default {
  darkMode: "media",
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        // 中性背景与清晰交互色
        surface: {
          DEFAULT: "#F5F6F8",
          50: "#FFFFFF",
          100: "#F1F3F5",
          200: "#E2E5EA",
        },
        // 墨字
        ink: {
          DEFAULT: "#111827",
          soft: "#273244",
          dim: "#596273",
          faint: "#8B93A1",
        },
        // 交互主色
        action: {
          50: "#EEF4FF",
          100: "#DCE8FF",
          200: "#BDD2FF",
          300: "#8DB3FF",
          400: "#5B8BFA",
          500: "#3268E8",
          600: "#1F54D1",
          700: "#183FA5",
          800: "#173781",
          900: "#102654",
        },
        line: "#E2E5EA",
        success: "#2E7D68",
        err: "#C0392B",
      },
      fontFamily: {
        serif: ['"Noto Serif SC"', '"Songti SC"', 'Georgia', 'serif'],
        sans: ['"Noto Sans SC"', 'Inter', 'system-ui', 'sans-serif'],
      },
      borderRadius: {
        xl: "1rem",
        "2xl": "1.25rem",
        "3xl": "1.75rem",
      },
      boxShadow: {
        soft: "0 10px 36px rgba(16,38,84,0.08)",
        card: "0 4px 20px rgba(16,38,84,0.07)",
        lift: "0 22px 70px rgba(16,38,84,0.16)",
      },
      keyframes: {
        fadeIn: { "0%": { opacity: "0", transform: "translateY(8px)" }, "100%": { opacity: "1", transform: "translateY(0)" } },
        slideUp: { "0%": { opacity: "0", transform: "translateY(16px)" }, "100%": { opacity: "1", transform: "translateY(0)" } },
        marquee: { "0%": { transform: "translateX(0)" }, "100%": { transform: "translateX(-50%)" } },
      },
      animation: {
        fadeIn: "fadeIn .5s ease both",
        slideUp: "slideUp .6s ease both",
      },
    },
  },
  plugins: [],
};
