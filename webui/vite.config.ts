import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { fileURLToPath, URL } from 'node:url'

// Same-origin deployment: the control plane serves the built SPA from static
// root and /api/* stays on the same host, so no dev proxy is configured.
export default defineConfig({
  // Relative addresses, so that the panel also works under a path: https://example.com/shop/
  base: './',
  plugins: [react()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    // The panel of an account and the profile in front of several accounts.
    rollupOptions: { input: { index: fileURLToPath(new URL('./index.html', import.meta.url)), profile: fileURLToPath(new URL('./profile.html', import.meta.url)) } },
  },
})
