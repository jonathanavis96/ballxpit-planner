// What to do with a layout the search found, beside its gain. With the helper: send it and harvest (Apply opens its
// question at once), or send it without harvesting. Without: write it into the save file, or follow the moves by hand.
// A result already in use (the way back from Apply) goes on without being put into the editor again.
import { leavesLine, type SearchResult } from '../engine';
import { acceptProposal, discardResult, go, optimiseTab, playMode, readyHelper, resultInUse, searchAgain, sendAsked } from '../state';
import { UIIcon } from './Icon';

export function ResultActions({ prop }: { prop: SearchResult }) {
  const helper = !!readyHelper.value && playMode.value === 'auto';
  const inUse = resultInUse(prop);
  const use = () => { if (!inUse) acceptProposal(prop); };
  const apply = (ask: 'harvest' | 'send' | null) => { use(); sendAsked.value = ask; go('apply'); };
  // build first: a layout whose check leaves build or unlock sites unreached says so beside its buttons (never blocked)
  const leaves = leavesLine(prop.leaves);
  return (
    <div class="result-actions">
      {leaves ? <p class="warn" role="note">{leaves}</p> : null}
      {prop.faults && prop.faults !== 'none' ? <p class="muted" role="note">Left as it is: {prop.faults}</p> : null}
      {helper ? (
        <button type="button" data-track="send_and_harvest" class="btn btn-primary btn-l" onClick={() => apply('harvest')}><UIIcon name="harvest" /> Send to game and harvest</button>
      ) : (
        <button type="button" class="btn btn-primary btn-l" onClick={() => { optimiseTab.value = 'steps'; }}><UIIcon name="steps" /> Show me the moves</button>
      )}
      <div class="row">
        <button type="button" class="btn" onClick={() => apply(helper ? 'send' : null)}>{helper ? 'Send without harvesting' : 'Put it in my save file'}</button>
        <button type="button" class="btn" onClick={() => { use(); go('town'); }}>Edit it</button>
        <button type="button" class="btn search-again" onClick={() => { searchAgain.value = true; }}><UIIcon name="bolt" /> Search again</button>
        {inUse ? null : <button type="button" class="btn btn-quiet" onClick={discardResult}>Discard</button>}
      </div>
      {inUse ? <p class="muted in-use">In use: this layout is the one in your town plan.</p> : null}
    </div>
  );
}
