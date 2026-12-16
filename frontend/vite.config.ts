import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The API (FastAPI) runs on :8000 in development. In production the built files are served by the API itself.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8000',
      '/mcp': 'http://127.0.0.1:8000',
    },
  },
  build: {
    outDir: 'dist',
  },
})
