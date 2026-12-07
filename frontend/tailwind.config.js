/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      // "Modern AI chat" palette with ABDM navy as the one accent (PRODUCT.md:
      // part of the ABDM family). Text tones meet 4.5:1 on white.
      colors: {
        bg: "#ffffff",
        surface: "#ffffff",
        "surface-alt": "#f4f5f7",
        line: { DEFAULT: "#e5e7eb", strong: "#d1d5db" },
        ink: { DEFAULT: "#111827", muted: "#4b5563", faint: "#6b7280" },
        brand: {
          DEFAULT: "#264488", // ABDM navy
          dark: "#1b346e",
          mid: "#3a5ba3",
          light: "#eef2fa",
        },
        gold: { DEFAULT: "#b08400", bg: "#fcf8ea", border: "#e3cf8f" },
        danger: { DEFAULT: "#a52c2c", bg: "#fbeded", border: "#e6b0b0" },
        warn: { DEFAULT: "#8a5512", bg: "#fbf2e6", border: "#e6c79a" },
        good: { bg: "#eaf6ee", border: "#2f9e44", text: "#1f7a32" },
        info: { bg: "#eef4f6" },
      },
      fontFamily: {
        sans: ["Inter", "system-ui", '"Segoe UI"', "Roboto", '"Noto Sans Devanagari"', "sans-serif"],
        mono: ['"Cascadia Code"', "Consolas", "Menlo", "monospace"],
      },
      borderRadius: {
        DEFAULT: "8px",
        sm: "5px",
        lg: "12px",
      },
      boxShadow: {
        soft: "0 1px 2px rgba(17, 24, 39, .06)",
        pop: "0 4px 18px rgba(17, 24, 39, .10)",
      },
    },
  },
  plugins: [],
};
