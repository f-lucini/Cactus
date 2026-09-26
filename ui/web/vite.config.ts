import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 3000,
    proxy: {
      // The server's Web UI port, fixed for development with CACTUS_UI_PORT
      // (the API port turns browsers away).
      '/api': {
        target: `http://127.0.0.1:${process.env.CACTUS_UI_PORT ?? '8421'}`,
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: true,
  },
});
