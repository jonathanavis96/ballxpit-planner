// What to do with a layout the search found, beside its gain. With the helper: send it and harvest (Apply opens its
// question at once), or send it without harvesting. Without: write it into the save file, or follow the moves by hand.
import type { SearchResult } from '../engine';
import { forgetFound } from '../lib/foundStore';
import { acceptProposal, go, optimiseTab, playMode, proposal, readyHelper, sendAsked } from '../state';
import { UIIcon } from './Icon';

export function ResultActions({ prop }: { prop: SearchResult }) {
  const helper = !!readyHelper.value && playMode.value === 'auto';
  const apply = (ask: 'harvest' | 'send' | null) => { acceptProposal(prop); sendAsked.value = ask; go('apply'); };
  return (
    <div class="result-actions">
      {helper ? (
        <button type="button" class="btn btn-primary btn-l" onClick={() => apply('harvest')}><UIIcon name="harvest" /> Send to game and harvest</button>
      ) : (
        <button type="button" class="btn btn-primary btn-l" onClick={() => { optimiseTab.value = 'steps'; }}><UIIcon name="steps" /> Show me the moves</button>
      )}
      <div class="row">
        <button type="button" class="btn" onClick={() => apply(helper ? 'send' : null)}>{helper ? 'Send without harvesting' : 'Put it in my save file'}</button>
        <button type="button" class="btn" onClick={() => { acceptProposal(prop); go('town'); }}>Edit it</button>
        <button type="button" class="btn btn-quiet" onClick={() => { forgetFound(); proposal.value = null; }}>Discard</button>
      </div>
    </div>
  );
}
