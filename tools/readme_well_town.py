#!/usr/bin/env python3
"""The README's wedge GIF town: the site's demo town with a Wishing Well added (the demo town has none).

    python3 tools/readme_well_town.py OUT.yankai [--at X Y]

The demo town (web/app/src/data/demo-town.yankai, a save the game wrote, checked for names and paths) gets a Wishing
Well built at X, Y (default 13, 13: an empty cell inside the town, away from the bottom row, so the save's own launch
is an ordinary one). The Well is built by the save writer exactly as the game builds it (tools/save_buy.py "build"),
with three changes made for this picture only: the Well's blueprint is marked owned, its build cost is waived (the demo
has 21 gold), and it is finished at once (CurState 0; the Well needs no scaffold bounces). Nothing else in the save
changes. The result is for web/app/scripts/readme-wedge.mjs; it is not a save to play.
"""
import argparse
import copy
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import save_buy as sb  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DEMO = os.path.join(HERE, '..', 'web', 'app', 'src', 'data', 'demo-town.yankai')
WELL = 'kWishingWell'


def well_town(data: bytes, x: int, y: int) -> bytes:
    buf = bytearray(data)
    root, _ = sb.parse(bytes(buf))
    type_id = sb.B[WELL]['type_id']
    bp = [b for b in sb.sl.arr(root['Blueprints']) if b['TgtBuilding'] == type_id]
    if len(bp) != 1:
        raise sb.SaveError('the save has no Wishing Well blueprint entry')
    p, entry = bp[0]['$off']['HasBlueprint']
    if entry != 43:  # Odin's boolean entry: one byte
        raise sb.SaveError(f'HasBlueprint is entry {entry}, expected a boolean (43)')
    buf[p] = 1
    # waive the cost in save_buy's own table (this process only: the script writes one picture's town and exits)
    d = copy.deepcopy(sb.B[WELL])
    d['build_cost'] = {}
    sb.B[WELL] = d
    out, _ = sb.build(bytes(buf), [{'kind': 'build', 'type': WELL, 'place': [x, y, 0]}])
    out = bytearray(out)
    root, _ = sb.parse(bytes(out))
    wells = [b for b in sb.sl.buildings(root) if b['Type'] == type_id]
    if len(wells) != 1:
        raise sb.SaveError(f'expected one Wishing Well after the build, found {len(wells)}')
    sb.put(out, wells[0]['$off']['CurState'], sb.INT_FMT, 0)
    return bytes(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('out')
    ap.add_argument('--at', nargs=2, type=int, default=[13, 13], metavar=('X', 'Y'))
    ap.add_argument('--demo', default=DEMO, help='the town to add the Well to (default: the demo town)')
    a = ap.parse_args()
    with open(a.demo, 'rb') as f:
        data = f.read()
    out = well_town(data, *a.at)
    with open(a.out, 'wb') as f:
        f.write(out)
    print(f'wrote {a.out} ({len(out)} bytes): the demo town with a Wishing Well at {a.at[0]}, {a.at[1]}')


if __name__ == '__main__':
    main()
