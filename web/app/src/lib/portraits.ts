// Our own pixel portrait for every character: one 12 x 12 bust in the site's style, dressed per character with
// headgear, colours and one extra (a beard, a mask, a ball...). Drawn for this site, not the game's art; the game's
// real art is shown instead only when the player's helper serves it from their own install (components/Portrait.tsx).
import { PAL } from './icons';

/** The site's palette plus skin, hair and ink for faces. '.' is clear; '_' clears what is under it. */
export const PORTRAIT_PAL: Record<string, string> = {
  ...PAL,
  T: '#e9bb8f', t: '#b07a52', M: '#a8714a', m: '#72482c',
  H: '#ddd5c4', h: '#8e8675', X: '#120d09', Q: '#7a4a2a', k: '#3a2c20',
};

const BASE = [
  '............',
  '............',
  '....tttt....',
  '...tTTTTt...',
  '...TTTTTT...',
  '...TXTTXT...',
  '...TTTTTT...',
  '...tTttTt...',
  '....tTTt....',
  '..ccccccccc.',
  '.cCCCCCCCCCc',
  '.cCCCCCCCCCc',
];

// Headgear: drawn over the bare head. 'a'/'A' are the hat's dark and light colour, chosen per character.
const HATS: Record<string, string[]> = {
  helmet: [
    '.....aa.....', '....aAAa....', '...aAAAAa...', '..aAAAAAAa..', '..aA.aa.Aa..', '..a......a..',
  ],
  hood: [
    '............', '....aaaa....', '...aAAAAa...', '..aAAAAAAa..', '..aA....Aa..', '..aA....Aa..',
    '..aA....Aa..', '..aA....Aa..', '..aAA..AAa..',
  ],
  cowboy: ['....aaaa....', '...aAAAAa...', '...aAAAAa...', 'aaaaaaaaaaaa'],
  miner: ['.....YY.....', '....aYYa....', '...aAAAAa...', '..aaaaaaaa..'],
  hair: ['............', '............', '...aaaaaa...', '...aA..Aa...'],
  longhair: [
    '............', '....aaaa....', '...aAAAAa...', '..aA....Aa..', '..aA....Aa..', '..aA....Aa..',
    '..aA....Aa..', '..a......a..', '..a......a..',
  ],
  wild: ['..a.a..a.a..', '.aAaAaaAaAa.', '..aAAAAAAa..', '..a......a..', '.a........a.'],
  crown: ['...a.aa.a...', '...aAaaAa...', '...AAAAAA...'],
  tophat: ['...aaaaaa...', '...aAAAAa...', '...aRRRRa...', '.aaaaaaaaaa.'],
  bicorne: ['............', '....aAAa....', '..aAAAAAAa..', '.aaaaYaaaaa.'],
  chef: ['...aAAAAa...', '..aAAAAAAa..', '..aAAAAAAa..', '...aaaaaa...'],
  jester: ['.Y........Y.', '.aA......bB.', '..aAA..bBB..', '...aAAbBB...'],
  party: ['.....Y......', '.....a......', '....aAa.....', '....AaA.....', '...aAAAa....'],
  mohawk: ['.....aa.....', '.....Aa.....', '.....Aa.....', '.....aa.....'],
  beanie: ['.....Y......', '....aAAa....', '...aAAAAa...', '...aaaaaa...'],
  cap: ['............', '....aaaa....', '...aAAAAa...', '...aaaaaaaa.'],
  bun: ['.....aa.....', '.....aa.....', '...aAAAAa...', '...a....a...'],
  headband: ['............', '............', '...aaaaaa...', '...AAAAAA...'],
  visor: [
    '............', '....aaaa....', '...aAAAAa...', '..aAAAAAAa..', '..aAAAAAAa..', '..aXXXXXXa..',
    '..aAAAAAAa..', '..aAAAAAAa..', '...aAAAAa...',
  ],
  bald: ['............', '............', '....tTTt....'],
};

// Extras: drawn last, over the hat and the face.
const EXTRAS: Record<string, string[]> = {
  beard: ['', '', '', '', '', '', '...H....H...', '...HHHHHH...', '...hHHHHh...', '....hHHh....'],
  moustache: ['', '', '', '', '', '', '', '...hHXXHh...'],
  glasses: ['', '', '', '', '', '..sSSsSSSs..', '...S.SS.S...'],
  monocle: ['', '', '', '', '', '......YYY...', '......Y.Y...'],
  goggles: ['', '', '', '', '...nNNNNn...', '...NCnnCN...'],
  mask: ['', '', '', '', '', '...KXKKXK...'],
  cover: ['', '', '', '', '', '', '...KKKKKK...', '...KKKKKK...', '....KKKK....'],
  scar: ['', '', '', '', '....r.......', '.....r......', '......r.....'],
  shield: ['', '', '', '', '', '', '', '........ssss', '........sSSs', '........sYYs', '........sSSs', '.........ss.'],
  bird: ['', '', '', '', '', '', '.bb.........', 'bBBb........', '.bBYb.......'],
  ball: ['', '', '', '', '', '', '', '', '', '.....LL.....', '....LLLl....', '.....ll.....'],
  star: ['', '', '', '', '', '', '', '', '', '', '...Y........', '..YYY.......'],
  halo: ['..YYYYYYYY..', '.Y........Y.'],
  heart: ['', '', '', '', '', '', '', '', '', '', '....R.R.....', '.....R......'],
  lips: ['', '', '', '', '', '', '', '....RRRR....'],
  blush: ['', '', '', '', '', '', '...R....R...'],
  glow: ['C..........C', '..C......C..', '', '.C........C.', '', 'C..........C', '', '.C........C.'],
  eye: ['', '', '', '', '', '.....RR.....', '.....RR.....'],
};

interface Dress { hat: string; a: string; A: string; cloth: [string, string]; dark?: boolean; extra?: string[] }

/** Per character: what they wear. Picked from each character's description in the game data. */
const DRESS: Record<string, Dress> = {
  kDefault: { hat: 'helmet', a: 's', A: 'S', cloth: ['r', 'R'] },
  kRecaller: { hat: 'hood', a: 'p', A: 'P', cloth: ['p', 'P'] },
  kItchyFinger: { hat: 'cowboy', a: 'b', A: 'B', cloth: ['b', 'B'], extra: ['star'] },
  kTunneller: { hat: 'miner', a: 'w', A: 'W', cloth: ['b', 'B'], dark: true },
  kTiptoer: { hat: 'beanie', a: 'K', A: 'k', cloth: ['K', 's'], extra: ['mask'] },
  kCogitator: { hat: 'bald', a: 't', A: 'T', cloth: ['l', 'L'], extra: ['beard'] },
  kTactician: { hat: 'bicorne', a: 'n', A: 'N', cloth: ['n', 'N'], extra: ['moustache'] },
  kSpendthrift: { hat: 'tophat', a: 'K', A: 'k', cloth: ['w', 'W'] },
  kEmbedded: { hat: 'bald', a: 't', A: 'T', cloth: ['s', 'S'], dark: true, extra: ['scar'] },
  kRadicalAI: { hat: 'visor', a: 's', A: 'S', cloth: ['s', 'S'], extra: ['eye'] },
  kEmptyNester: { hat: 'bun', a: 'h', A: 'H', cloth: ['g', 'G'] },
  kShade: { hat: 'hood', a: 'K', A: 'k', cloth: ['K', 'k'], extra: ['cover'] },
  kCohabitants: { hat: 'longhair', a: 'Q', A: 'b', cloth: ['f', 'F'], extra: ['heart'] },
  kPhysicist: { hat: 'wild', a: 'h', A: 'H', cloth: ['l', 'L'], extra: ['goggles'] },
  kBrickHead: { hat: 'helmet', a: 'b', A: 'B', cloth: ['s', 'S'], dark: true, extra: ['shield'] },
  kSisyphus: { hat: 'crown', a: 'y', A: 'Y', cloth: ['p', 'P'], extra: ['beard'] },
  kFlagellant: { hat: 'hood', a: 'b', A: 'B', cloth: ['b', 'B'] },
  kWimp: { hat: 'jester', a: 'r', A: 'R', cloth: ['r', 'Y'] },
  kPackRat: { hat: 'beanie', a: 'g', A: 'G', cloth: ['b', 'B'], extra: ['beard'] },
  kFalconer: { hat: 'cap', a: 'g', A: 'G', cloth: ['g', 'G'], extra: ['bird'] },
  kCarouser: { hat: 'party', a: 'f', A: 'F', cloth: ['r', 'R'], extra: ['blush'] },
  kBackpacker: { hat: 'cap', a: 'n', A: 'N', cloth: ['n', 'N'], dark: true, extra: ['ball'] },
  kInfluencer: { hat: 'longhair', a: 'w', A: 'W', cloth: ['l', 'L'], extra: ['halo'] },
  kSentinel: { hat: 'helmet', a: 'n', A: 'N', cloth: ['n', 'N'], extra: ['glasses'] },
  kWallBreaker: { hat: 'mohawk', a: 'r', A: 'R', cloth: ['s', 'S'], dark: true },
  kRecollector: { hat: 'hood', a: 'c', A: 'C', cloth: ['c', 'C'], extra: ['ball'] },
  kScandalmonger: { hat: 'longhair', a: 'p', A: 'P', cloth: ['p', 'P'], extra: ['lips'] },
  kScrupulous: { hat: 'tophat', a: 'K', A: 'k', cloth: ['K', 's'], extra: ['monocle', 'moustache'] },
  kPotager: { hat: 'chef', a: 'l', A: 'L', cloth: ['l', 'L'], dark: true },
  kRightHandMan: { hat: 'headband', a: 'r', A: 'R', cloth: ['r', 'R'], dark: true },
  kConduit: { hat: 'bald', a: 't', A: 'T', cloth: ['c', 'C'], extra: ['glow'] },
};
const FALLBACK: Dress = { hat: 'hair', a: 'b', A: 'B', cloth: ['s', 'S'] };

function over(grid: string[][], rows: string[], map: (ch: string) => string = (c) => c) {
  rows.forEach((row, y) => {
    for (let x = 0; x < row.length && x < 12; x++) {
      const ch = row[x];
      if (ch === '.') continue;
      grid[y][x] = ch === '_' ? '.' : map(ch);
    }
  });
}

/** The 12 x 12 grid of a character's portrait, one palette letter per pixel. */
export function portraitGrid(type: string): string[] {
  const d = DRESS[type] ?? FALLBACK;
  const skin = (ch: string) => (d.dark ? ({ T: 'M', t: 'm' } as Record<string, string>)[ch] ?? ch : ch);
  const grid = BASE.map((r) => [...r].map((ch) => (ch === 'c' ? d.cloth[0] : ch === 'C' ? d.cloth[1] : skin(ch))));
  over(grid, HATS[d.hat] ?? HATS.hair, (ch) => (ch === 'a' ? d.a : ch === 'A' ? d.A : skin(ch)));
  for (const e of d.extra ?? []) over(grid, EXTRAS[e] ?? []);
  return grid.map((r) => r.join(''));
}

/** Characters with a portrait of their own (the rest get the fallback bust). */
export const hasPortrait = (type: string) => type in DRESS;

/** One SVG path per colour, for a grid drawn on a 1-unit pixel grid. */
export function portraitPaths(grid: string[]): { fill: string; d: string }[] {
  const by = new Map<string, string[]>();
  grid.forEach((row, y) => {
    for (let x = 0; x < row.length; x++) {
      const ch = row[x];
      if (ch === '.' || !PORTRAIT_PAL[ch]) continue;
      let n = 1;
      while (row[x + n] === ch) n++;
      (by.get(ch) ?? by.set(ch, []).get(ch)!).push(`M${x} ${y}h${n}v1h-${n}z`);
      x += n - 1;
    }
  });
  return [...by].map(([ch, d]) => ({ fill: PORTRAIT_PAL[ch], d: d.join('') }));
}
