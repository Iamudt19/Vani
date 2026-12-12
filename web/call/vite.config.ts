import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const voicePort = process.env.VITE_VOICE_PORT || process.env.VANI_PORT || "8770";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/ws": {
        target: `ws://127.0.0.1:${voicePort}`,
        ws: true,
      },
      "/api": {
        target: `http://127.0.0.1:${voicePort}`,
      },
      "/verify": {
        target: `http://127.0.0.1:${voicePort}`,
      },
      "/checkout": {
        target: `http://127.0.0.1:${voicePort}`,
      },
      "/webhooks": {
        target: `http://127.0.0.1:${voicePort}`,
      },
      "/health": {
        target: `http://127.0.0.1:${voicePort}`,
      },
    },
  },
});
