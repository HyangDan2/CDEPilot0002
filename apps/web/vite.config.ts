import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 백엔드(CHAI Host) 주소. apps/host/.env의 CHAI_API_ORIGIN과 기본값을 맞춘다.
const API_ORIGIN = process.env.CHAI_API_ORIGIN ?? "http://127.0.0.1:8787";
const PORT = Number(process.env.CHAI_WEB_PORT ?? 5173);

function normalizeBase(raw: string | undefined): string {
  const value = (raw ?? "/").trim();
  if (!value || value === "/") return "/";
  const withLead = value.startsWith("/") ? value : `/${value}`;
  return withLead.endsWith("/") ? withLead : `${withLead}/`;
}

const BASE_PATH = normalizeBase(process.env.VITE_BASE_PATH);

export default defineConfig({
  base: BASE_PATH,
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: PORT,
    strictPort: true,
    proxy: {
      "/v1": {
        target: API_ORIGIN,
        changeOrigin: false,
        // SSE: 프록시 버퍼링 없이 스트림을 그대로 통과시킨다
        configure: (proxy) => {
          proxy.on("proxyRes", (proxyRes) => {
            if (proxyRes.headers["content-type"]?.includes("text/event-stream")) {
              proxyRes.headers["cache-control"] = "no-cache";
            }
          });
        },
      },
      "/healthz": { target: API_ORIGIN, changeOrigin: false },
    },
  },
});
