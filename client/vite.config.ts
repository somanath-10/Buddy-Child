import { defineConfig } from 'vite';

export default defineConfig({
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: { '/api': 'http://127.0.0.1:8787' },
    fs: {
      strict: true,
      allow: [new URL('.', import.meta.url).pathname],
      deny: ['**/.runtime/**', '**/.env*', '**/session.token', '**/studio.sqlite3*'],
    },
  },
  build: { sourcemap: false },
});
