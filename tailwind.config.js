/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    "./app/**/*.{js,jsx}",
    "./components/**/*.{js,jsx}",
  ],
  theme: {
    extend: {
      colors: {
        surface: {
          1: "#f7f7f8",
          2: "#ffffff",
        },
        border: {
          DEFAULT: "#e5e5e8",
          strong: "#cfcfd4",
        },
        text: {
          primary: "#1a1a1e",
          secondary: "#5c5c63",
          muted: "#94949c",
        },
        verdict: {
          supportedBg: "#e9f7ef",
          supportedText: "#1e7d43",
          unsupportedBg: "#fdecec",
          unsupportedText: "#c23a3a",
          mixedBg: "#fff6e6",
          mixedText: "#a66a12",
          accent: "#2f6fed",
          accentBg: "#eaf1fe",
        },
      },
      borderRadius: {
        card: "12px",
      },
    },
  },
  plugins: [],
};
