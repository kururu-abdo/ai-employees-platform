import { defineConfig } from "vite";
import tailwindcss from "@tailwindcss/vite";
export default defineConfig({
  plugins: [tailwindcss()],
  build: { assetsInlineLimit: 0, outDir: "../app/static", emptyOutDir: true },
  server: {
    proxy: {
      "^/(auth/|admin/|public/|knowledge/|company|contracts|subscriptions|invoices|employees|audit|conversations|connectors|leads)":
        "http://127.0.0.1:8000",
    },
  },
});
