// Where the source and the helper download live. Change these lines in a fork.
export const SOURCE_URL = 'https://github.com/jonathanavis96/ballxpit-planner';
// The helper .exe is served by the site itself, so the button downloads the file at once (no GitHub page, and it works
// while the source repository is private). `npm run fetch-helper` copies the latest release asset into
// public/download/ before a build and deploy; HELPER_RELEASE_URL is where it comes from.
export const HELPER_EXE_URL = '/download/ballxpit-helper.exe';
export const HELPER_RELEASE_URL = `${SOURCE_URL}/releases/latest/download/ballxpit-helper.exe`;
export const HELPER_DOCS_URL = `${SOURCE_URL}/blob/main/helper/README.md`;
// The footer's credits.
export const AUTHOR_URL = 'https://jonathan.alldonesites.com';
export const HOST_URL = 'https://alldonesites.com';
