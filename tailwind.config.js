/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    "./gateway/static/**/*.html",
    "./gateway/static/assets/**/*.js",
  ],
  theme: {
    extend: {
      fontFamily: {
        sans: [
          "Inter",
          "system-ui",
          "-apple-system",
          "Segoe UI",
          "Roboto",
          "Helvetica Neue",
          "Arial",
          "sans-serif",
        ],
      },
      boxShadow: {
        card: "0 1px 2px rgba(15, 23, 42, .04), 0 1px 3px rgba(15, 23, 42, .04)",
        pop: "0 20px 48px -20px rgba(15, 23, 42, .35)",
      },
    },
  },
  plugins: [],
};
