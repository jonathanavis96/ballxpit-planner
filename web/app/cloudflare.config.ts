// The website: the static build of this app (dist/) served by Cloudflare Workers as static assets.
// The one piece of Worker code joins the helper .exe from its parts (scripts/cf-output.mjs: assets are 25 MiB at most)
// and keeps a missing file's 404 out of caches.
// Deploy (needs CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID, or `cf auth login`):
//   npm run fetch-helper && npm run build && node scripts/cf-output.mjs && npx --yes cf@1.0.0-rc.7 deploy --prebuilt
// (fetch-helper puts the helper .exe from the latest release in public/download/, so the site serves it.)
// A plain object rather than defineConfig() from "cf/config", so the app needs no extra dependency.
export default {
  worker: {
    name: 'ballxpit-planner',
    compatibilityDate: '2026-12-01',
    domains: ['ballxpit.alldonesites.com'],
    workersDev: true,
  },
};
