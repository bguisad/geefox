import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import path from "node:path";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
      "@protocol": path.resolve(__dirname, "../protocol"),
    },
  },
  server: {
    port: 5173,
    fs: {
      allow: [".."],
    },
    proxy: {
      "/api/actuator": {
        target: "http://127.0.0.1:8765",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api\/actuator/, ""),
      },
      "/artifacts": {
        target: "http://127.0.0.1:8765",
        changeOrigin: true,
      },
      "/ws/actuator": {
        target: "ws://127.0.0.1:8765",
        ws: true,
        rewrite: (p) => p.replace(/^\/ws\/actuator/, "/ws"),
      },
      "/api/agent": {
        target: "http://127.0.0.1:8766",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api\/agent/, ""),
      },
    },
  },
});
