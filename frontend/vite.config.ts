import { defineConfig } from "vite";

export default defineConfig({
  appType: "spa",
  envDir: false,
  publicDir: false,
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    cors: false,
    fs: { allow: ["."] },
    proxy: {
      "^/api(?:/|\\?|$)": "http://127.0.0.1:8000",
    },
  },
});
