// Where the source and the helper download live. Change these lines in a fork.
export const SOURCE_URL = 'https://github.com/jonathanavis96/ballxpit-planner';
// The helper .exe is served by the site itself, so the button downloads the file at once (no GitHub page, and it works
// while the source repository is private). `npm run fetch-helper` copies the latest release asset into
// public/download/ before a build and deploy; HELPER_RELEASE_URL is where it comes from.
export const HELPER_EXE_URL = '/download/ballxpit-helper.exe';
export const HELPER_RELEASE_URL = `${SOURCE_URL}/releases/latest/download/ballxpit-helper.exe`;
export const HELPER_DOCS_URL = `${SOURCE_URL}/blob/main/helper/README.md`;
export const HELPER_ANTIVIRUS_URL = `${SOURCE_URL}/blob/main/docs/faq.md#my-antivirus-stopped-the-helper`;
// The footer's credits.
export const AUTHOR_URL = 'https://jonathan.alldonesites.com';
export const HOST_URL = 'https://alldonesites.com';
// The site's own host: the anonymous usage counts (lib/usage.ts) and Google Analytics (lib/analytics.ts) run only there,
// never in development, a preview or a fork's own deploy.
export const SITE_HOST = 'ballxpit.alldonesites.com';
// Google Analytics 4: the site's web stream (property "BALL x PIT Planner", stream 16501228737, made 8 Dec 2026). '' takes
// it out of the page; the footer's line follows it.
export const GA4_ID = 'G-MFVPNKPZDK';
