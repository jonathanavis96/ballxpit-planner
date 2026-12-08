import { render } from 'preact';
import '@fontsource/pixelify-sans/500.css';
import '@fontsource/pixelify-sans/700.css';
import '@fontsource/barlow/400.css';
import '@fontsource/barlow/500.css';
import '@fontsource/barlow/600.css';
import '@fontsource/barlow-semi-condensed/500.css';
import '@fontsource/barlow-semi-condensed/600.css';
import '@fontsource/barlow-semi-condensed/700.css';
import './styles/font-fallbacks.css';
import './styles/tokens.css';
import './styles/app.css';
import './styles/crt.css';
import './styles/intro.css';
// the start page uses its .demo-cta row rule, so it loads with the page, not with the lazy DemoTour sheet
import './styles/demo.css';
import { App } from './app';
import { resumeDemo } from './lib/demo';
import { repeatEarlyClick } from './lib/earlyClick';
import { installStaleChunkReload } from './lib/staleChunk';
import { installSiteVersionCheck } from './lib/siteVersion';
import { startAnalytics } from './lib/analytics';
import { countVisit } from './lib/usage';
// a page opened before a deploy reloads once when the old build's chunks are gone (lib/staleChunk)
installStaleChunkReload();
// and a tab left open across a deploy is told its page is older than the site (lib/siteVersion, the bar in app.tsx)
installSiteVersionCheck();
// Buy next runs by itself a moment after a save loads
void import('./lib/buyStore');

// The start page arrives already drawn (index.html, prerendered at build time by src/prerender.tsx): render() takes
// that markup over in place
render(<App />, document.getElementById('app')!);
repeatEarlyClick();
resumeDemo();
// the anonymous visit count and Google Analytics: on the site itself only, after the page is up (lib/usage, lib/analytics)
countVisit();
startAnalytics();
