import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const hasInstalledLucide = fs.existsSync(
  path.resolve(__dirname, 'node_modules/lucide-react/package.json'),
);

export default defineConfig({
  base: '/',
  plugins: [react()],
  resolve: {
    alias: hasInstalledLucide
      ? {}
      : {
          'lucide-react': path.resolve(__dirname, 'src/vendor/lucide-react.tsx'),
        },
  },
  server: {
    host: '127.0.0.1',
    port: 5175,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8098',
        changeOrigin: true,
      },
      '/health': {
        target: 'http://127.0.0.1:8098',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
  },
});
