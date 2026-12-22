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
  },
})
