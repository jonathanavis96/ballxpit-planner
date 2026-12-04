// The run's pictures: one small looping scene per stage, drawn from the site's own pixel icons (styles: .ra in app.css;
// still with reduced motion).
import { BuildingIcon, Glyph, ResIcon, UIIcon } from './Icon';

/** `art`: a stage id (lib/jobWords STEPS); one this page does not know (a newer helper's) gets the plain busy picture. */
export function RunArt({ art }: { art: string }) {
  switch (art) {
    case 'save': return <div class="ra ra-backup" aria-hidden="true"><span class="ra-screen"><Glyph name="scroll" size={34} /></span></div>;
    case 'close': return <div class="ra ra-close" aria-hidden="true"><span class="ra-screen"><UIIcon name="close" size={30} /></span></div>;
    case 'wait': return (
      <div class="ra ra-wait" aria-hidden="true">
        <svg viewBox="0 0 80 80"><circle class="ra-dial" cx="40" cy="40" r="30" /><circle class="ra-fill" cx="40" cy="40" r="30" pathLength="100" /></svg>
        <span class="ra-sprout"><BuildingIcon type="kWheatField" size={34} /></span>
      </div>
    );
    case 'presearch': case 'search': return <div class="ra ra-search" aria-hidden="true">{['kWheatField', 'kForest', 'kGoldMine', 'kBoulder'].map((t) => <span key={t}><BuildingIcon type={t} size={34} /></span>)}<UIIcon name="bolt" size={30} /></div>;
    case 'restore': case 'backup': return <div class="ra ra-backup" aria-hidden="true"><span><Glyph name="scroll" size={48} /></span><span><Glyph name="scroll" size={48} /></span></div>;
    // two buildings trade places on the town's grid, a third stays put
    case 'layout': return (
      <div class="ra ra-move" aria-hidden="true">
        <i class="ra-grid" />
        <span class="ra-a"><BuildingIcon type="kGoldMine" size={36} /></span>
        <span class="ra-b"><BuildingIcon type="kWheatField" size={36} /></span>
        <span class="ra-c"><BuildingIcon type="kForest" size={36} /></span>
      </div>
    );
    case 'view': return <div class="ra ra-view" aria-hidden="true"><span><UIIcon name="target" size={54} /></span></div>;
    case 'load': case 'start': return <div class="ra ra-start" aria-hidden="true"><span class="ra-screen"><UIIcon name="play" size={34} /></span></div>;
    // the launcher slides along the bottom wall to the planned spot, the ball riding on it
    case 'position': return (
      <div class="ra ra-walk" aria-hidden="true">
        <span class="ra-ground" /><span class="ra-mark" />
        <span class="ra-walker"><Glyph name="ball" size={18} /><Glyph name="launcher" size={34} /></span>
      </div>
    );
    // the dotted aim line sweeps, then locks onto the building it is meant to hit
    case 'aim': return (
      <div class="ra ra-aim" aria-hidden="true">
        <span class="ra-tgt"><BuildingIcon type="kBoulder" size={30} /></span>
        <svg viewBox="0 0 120 80"><path class="ad-arc" d="M24 72A38 38 0 0 1 96 72" /><line class="ra-line" x1="60" y1="72" x2="60" y2="14" /><circle class="ad-dot" cx="60" cy="72" r="5" /></svg>
      </div>
    );
    // off the launcher, onto the building, and back
    case 'launch': return (
      <div class="ra ra-launch" aria-hidden="true">
        <i class="ra-tgt"><BuildingIcon type="kBoulder" size={34} /></i>
        <i class="ra-pad"><Glyph name="launcher" size={30} /></i>
        {[0, 1, 2].map((i) => <span key={i}><Glyph name="ball" size={20} /></span>)}
      </div>
    );
    case 'harvest': return <div class="ra ra-bounce" aria-hidden="true"><i><BuildingIcon type="kWheatField" size={40} /></i><i><BuildingIcon type="kBoulder" size={40} /></i><span><Glyph name="ball" size={22} /></span></div>;
    case 'buy': return <div class="ra ra-move" aria-hidden="true">{['kGold', 'kWood', 'kStone'].map((r) => <span key={r}><ResIcon res={r} size={34} /></span>)}</div>;
    case 'read': return <div class="ra ra-read" aria-hidden="true">{['kWheat', 'kWood', 'kStone', 'kGold'].map((r) => <span key={r}><ResIcon res={r} size={30} /></span>)}</div>;
    default: return <div class="ra ra-launch" aria-hidden="true">{[0, 1, 2].map((k) => <span key={k}><Glyph name="ball" size={24} /></span>)}</div>;
  }
}
