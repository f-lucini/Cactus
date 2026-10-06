/**
 * The documentation as a static site (GitHub Pages): the same index.html with
 * the docs-site entry in place of the Web UI's, paths relative to the page so
 * it works under https://<owner>.github.io/<repo>/. The pages themselves are
 * written next to it by `python -m api.docs_site` (see docs/development.md).
 */
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';

function docsSiteEntry(): Plugin {
  return {
    name: 'cactus-docs-site-entry',
    transformIndexHtml: {
      order: 'pre',
      handler: (html) => html
        .replace('/src/main.tsx', '/src/docs-site/main.tsx')
        .replace('<title>Cactus</title>', '<title>Cactus documentation</title>')
        // No API to compare revisions with.
        .replace(/\s*<!-- The API revision[\s\S]*?<meta name="cactus-api-revision"[^>]*>/, '')
        .replace('src="/theme.js"', 'src="./theme.js"')
        .replace('href="/favicon.svg', 'href="./favicon.svg'),
    },
  };
}

export default defineConfig({
  plugins: [react(), docsSiteEntry()],
  base: './',
  build: {
    outDir: 'dist-docs',
    emptyOutDir: true,
  },
});
