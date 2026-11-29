import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// MTV_OUT=dist-test builds a preview copy (served on :8131 by tools/webtest.sh) without touching production (dist).
export default defineConfig({
  plugins: [react()],
  // Old chunks are kept (web/build.sh prunes them after 14 days): a tab opened before a deploy still finds them.
  build: { outDir: process.env.OUT || 'dist', emptyOutDir: false, sourcemap: false },
  server: { proxy: { '/api': 'http://127.0.0.1:8140' } },
  preview: { port: 8131, strictPort: true, host: '0.0.0.0', proxy: { '/api': { target: process.env.API || 'http://127.0.0.1:8140', ws: true } } },
})
