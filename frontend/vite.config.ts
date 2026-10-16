import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    port: 3173,
    proxy: {
      '/lsp': {
        target: 'ws://127.0.0.1:3000',
        ws: true,
        changeOrigin: true,
        rewrite: (path: string) => path.replace(/^\/lsp/, ''),
      },
      '/api': {
        target: 'http://127.0.0.1:3001',
        changeOrigin: true,
      },
    },
  },
})
