/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ['"Space Grotesk"', "system-ui", "sans-serif"],
        mono: ['"JetBrains Mono"', "ui-monospace", "monospace"],
      },
      colors: {
        ink: { 950: "#05070d", 900: "#0a0f1a", 800: "#111827", 700: "#1c2433" },
        glow: { cyan: "#22d3ee", teal: "#2dd4bf", violet: "#a78bfa", amber: "#fbbf24" },
      },
    },
  },
  plugins: [],
};
