// The website: the static build of this app (dist/) served by Cloudflare Workers as static assets, no Worker code.
// Deploy (needs CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID, or `cf auth login`):
//   npm run build && npx cf deploy ./dist
// A plain object rather than defineConfig() from "cf/config", so the app needs no extra dependency.
export default {
  worker: {
    name: 'ballxpit-planner',
    compatibilityDate: '2026-12-01',
    domains: ['ballxpit.alldonesites.com'],
    workersDev: true,
  },
};
