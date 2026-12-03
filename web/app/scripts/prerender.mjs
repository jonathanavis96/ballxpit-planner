// After `vite build`: the start page's HTML into dist/index.html, so its text paints with the CSS instead of after the
// script (the start page's Largest Contentful Paint). src/prerender.tsx is built for Node first
// (`vite build --ssr src/prerender.tsx --outDir .prerender`); this runs it and fills <div id="app"></div>.
// main.tsx then renders over that markup in place.
import { readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const app = join(dirname(fileURLToPath(import.meta.url)), '..');
const ssr = join(app, '.prerender/prerender.js');
const index = join(app, 'dist/index.html');
const { prerender } = await import(pathToFileURL(ssr).href);
const html = await prerender();
const page = readFileSync(index, 'utf8');
const target = '<div id="app"></div>';
if (!page.includes(target)) throw new Error(`prerender: ${index} has no ${target}`);
writeFileSync(index, page.replace(target, `<div id="app">${html}</div>`));
rmSync(join(app, '.prerender'), { recursive: true, force: true });
console.log(`prerender: start page written into dist/index.html (${html.length} characters of HTML)`);
