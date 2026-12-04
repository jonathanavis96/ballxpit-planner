// Who works where and the launch order the search chose: what the helper writes, and what a player without it sets by hand.
import type { StaffPlan } from '../engine';
import { hasStaffing, launchCrew, staffRows, type StaffRow } from '../lib/staffing';
import { charName } from '../lib/staff';
import { planned, readyHelper, town } from '../state';
import { BuildingIcon } from './Icon';
import { Portrait } from './Portrait';

function Who({ type, name }: { type: string | null; name: string | null }) {
  return type ? <span class="who"><Portrait type={type} size={24} />{name}</span> : <span class="who muted">nobody</span>;
}

function Row({ r }: { r: StaffRow }) {
  return (
    <li class={r.changed ? 'is-changed' : undefined}>
      <span class="staff-where"><BuildingIcon type={r.type} size={18} /> {r.name}{r.level != null ? <small class="muted">level {r.level}</small> : <small class="muted">planned</small>}</span>
      <span class="staff-who">
        {r.changed && r.level != null ? <><Who type={r.from} name={r.fromName} /><span class="staff-to" aria-hidden="true">→</span><span class="visually-hidden">changes to</span></> : null}
        {r.to ? <Who type={r.to} name={r.toName} /> : <b>left without a worker</b>}
        {r.goldDigger ? <span class="tag" title="Mines extra gold in a Gold Mine">Gold Digger</span> : null}
      </span>
    </li>
  );
}

/** `plan`: the staffing a layout came with (nothing shown without any); `order`: the launch's full worker order. */
export function WorkersPanel({ plan, order }: { plan: StaffPlan; order?: string[] }) {
  const tw = town.value;
  const rows = staffRows(tw, plan, planned.value);
  if (!hasStaffing(plan)) return null;
  const changed = rows.filter((r) => r.changed).length;
  const crew = launchCrew(tw, plan, { order });
  return (
    <section class="panel workers" aria-labelledby="workers-h">
      <header class="panel-head"><h2 id="workers-h">Who works where</h2>{changed ? <span class="count">{changed} {changed === 1 ? 'change' : 'changes'}</span> : null}</header>
      {changed ? (
        <ul class="staff-rows">{rows.map((r) => <Row key={r.id} r={r} />)}</ul>
      ) : (
        <>
          <p>Everyone is already in the right place.</p>
          {rows.length ? <details class="fold-inline"><summary>Everyone at work ({rows.length})</summary><ul class="staff-rows">{rows.map((r) => <Row key={r.id} r={r} />)}</ul></details> : null}
        </>
      )}
      {crew.length ? (
        <>
          <h3>Launch order</h3>
          <ol class="launch-crew" aria-label="Launch order">
            {crew.map((c, i) => <li key={c}><span class="crew-no">{i + 1}</span><Portrait type={c} size={30} /><span class="crew-name">{charName(tw, c)}</span></li>)}
          </ol>
        </>
      ) : null}
      {readyHelper.value ? <p class="hint">The helper puts everyone in place and sets this order.</p> : (
        <p class="hint">By hand in the game: {changed ? 'click each building that changes, choose Assign worker and pick the character. Then ' : ''}press E (View Workers) and put the workers in this order.</p>
      )}
    </section>
  );
}
