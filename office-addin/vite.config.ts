/**
 * Builds the task pane for the hub to serve under /office/, and serves it
 * on https://localhost:3000 for development, since Office only loads
 * add-ins over https.
 */
import { defineConfig } from "vite";

export default defineConfig(async ({ command }) => {
  let https;
  if (command === "serve") {
    // The certificates `npm run certs` installs, trusted by Office, which
    // would otherwise be installed here, asking for a password mid-start
    const certs = await import("office-addin-dev-certs");
    if (!certs.isCaCertificateInstalled()) {
      throw new Error("Run 'npm run certs' first, to serve over https");
    }
    https = await certs.getHttpsServerOptions();
  }
  return {
    base: command === "build" ? "/office/" : "/",
    build: {
      outDir: "dist",
      rollupOptions: { input: "taskpane.html" },
    },
    server: {
      port: 3000,
      strictPort: true,
      https,
      // A hub's API, reached through this server so it needn't allow this
      // origin, e.g., API_PROXY_TARGET=http://api.localhost
      proxy: process.env.API_PROXY_TARGET
        ? {
            "/_api": {
              target: process.env.API_PROXY_TARGET,
              changeOrigin: true,
              rewrite: (path: string) => path.replace(/^\/_api/, ""),
            },
          }
        : undefined,
    },
  };
});
