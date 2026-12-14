import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'node:path'

const DROP_FONT_ASSET_RE = /^assets\/(?:KaTeX_|codicon-|NotoSansThai-).*\.(?:ttf|woff2?|eot)$/
const DROP_FONT_FACE_RE = /@font-face\{[^}]*(?:KaTeX_|codicon-|NotoSansThai-)[^}]*\}/g

/** Drop desktop-only font assets (katex, codicons, NotoSansThai) that the installer UI never uses,
 *  while keeping `.brand-wing`, Tailwind tokens, and JetBrains Mono intact. */
function stripDesktopOnlyAssets(): Plugin {
  return {
    name: 'bootstrap:strip-desktop-only-assets',
    enforce: 'post',
    generateBundle(_options, bundle) {
      for (const [fileName, entry] of Object.entries(bundle)) {
        if (DROP_FONT_ASSET_RE.test(fileName)) {
          delete bundle[fileName]
          continue
        }
        if (fileName.endsWith('.css') && entry.type === 'asset' && typeof entry.source === 'string') {
          entry.source = entry.source.replace(DROP_FONT_FACE_RE, '')
        }
      }
    }
  }
}

// Hermes Setup — Tauri-targeted Vite config.
//
// Port 5175 keeps us out of the way of:
//   web       (vite default 5173)
//   apps/desktop dev     (5174 per its package.json)
//
// `clearScreen: false` is the Tauri convention — they spawn vite as a child
// process and want our errors to stay visible.

const host = process.env.TAURI_DEV_HOST

export default defineConfig({
  plugins: [stripDesktopOnlyAssets(), react(), tailwindcss()],
  resolve: {
    alias: {
      '@': path.resolve(import.meta.dirname, './src')
    }
  },
  clearScreen: false,
  server: {
    port: 5175,
    strictPort: true,
    host: host || '127.0.0.1',
    hmr: host
      ? {
          protocol: 'ws',
          host,
          port: 5176
        }
      : undefined,
    watch: {
      // Don't watch the Rust side — tauri-cli handles it.
      ignored: ['**/src-tauri/**']
    }
  },
  build: {
    target: 'esnext',
    outDir: 'dist',
    emptyOutDir: true
  }
})
