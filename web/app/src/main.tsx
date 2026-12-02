import { render } from 'preact';
import '@fontsource/pixelify-sans/500.css';
import '@fontsource/pixelify-sans/700.css';
import '@fontsource/barlow/400.css';
import '@fontsource/barlow/500.css';
import '@fontsource/barlow/600.css';
import '@fontsource/barlow-semi-condensed/500.css';
import '@fontsource/barlow-semi-condensed/600.css';
import '@fontsource/barlow-semi-condensed/700.css';
import './styles/tokens.css';
import './styles/app.css';
import './styles/crt.css';
import './styles/intro.css';
import { App } from './app';

render(<App />, document.getElementById('app')!);
