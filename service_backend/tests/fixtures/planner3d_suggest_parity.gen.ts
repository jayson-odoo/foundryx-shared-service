// Generates planner3d_suggest_parity.json from the TypeScript reference
// (service_frontend/lib/planner3d/suggest.ts + room.ts). Both the pytest port check and the vitest
// parity test read that JSON, so regenerate it whenever suggest.ts changes.
// Usage (node 22+, strips types): from the repo root
//   d=$(mktemp -d) && cp service_frontend/lib/planner3d/{suggest,room}.ts "$d"/ \
//     && sed -i "s#from './room'#from './room.ts'#" "$d"/suggest.ts \
//     && cp service_backend/tests/fixtures/planner3d_suggest_parity.gen.ts "$d"/gen.ts \
//     && node "$d"/gen.ts service_backend/tests/fixtures/planner3d_suggest_parity.json
import { writeFileSync } from 'node:fs';
import { suggestLayout, type SuggestCategory, type SuggestProduct } from './suggest.ts';
import { addItem, placeOpening, ROOM_HEIGHT_MM, type Design } from './room.ts';

type P = SuggestProduct;
const p = (code: string, cat: string, [l, w, h]: (number | null)[], front: 'length' | 'width' | null = null, mount: number | null = null): P =>
  ({ code, categoryCode: cat, lengthMm: l, widthMm: w, heightMm: h, frontSide: front, mountingHeightMm: mount });

const SAMPLE: P[] = [
  p('SMP-WC-01', 'toilets', [680, 380, 780], 'width'),
  p('SMP-VAN-80', 'basins', [800, 460, 850]),
  p('SMP-VAN-60', 'basins', [600, 460, 850]),
  p('SMP-MIR-01', 'mirrors', [600, 140, 700], null, 1150),
  p('SMP-SHW-01', 'showers', [900, 900, 60]),
  p('SMP-BTH-01', 'bathtubs', [1700, 750, 580]),
  p('SMP-TAL-01', 'storage', [400, 350, 1800]),
];
const CATS = ['toilets', 'basins', 'mirrors', 'showers', 'bathtubs', 'storage'].map((code, i) => ({ code, name: code, displayOrder: i }));

const room = (w: number, l: number): Design => ({ room: { widthMm: w, lengthMm: l, heightMm: ROOM_HEIGHT_MM }, openings: [], items: [] });

interface Case {
  name: string;
  input: { design: Design; products: P[]; categories: SuggestCategory[] };
  expected: { design: Design; addedIds: string[]; leftOut: string[] };
}
const cases: Case[] = [];
function add(name: string, design: Design, products: P[], categories: SuggestCategory[]) {
  let n = 0;
  const out = suggestLayout(design, products, categories, () => `s${++n}`);
  cases.push({ name, input: { design, products, categories }, expected: { design: out.design, addedIds: out.addedIds, leftOut: out.leftOut } });
}

add('empty default room', room(2400, 1800), SAMPLE, CATS);
add('small room leaves big items out', room(1200, 1500), SAMPLE, CATS);
add('large room fits everything', room(4000, 3000), SAMPLE, CATS);
add('door and window', placeOpening(placeOpening(room(2400, 1800), 'door', 'south', 1200), 'window', 'north', 1200), SAMPLE, CATS);
add('door on the west wall', placeOpening(room(2000, 2600), 'door', 'west', 500), SAMPLE, CATS);
{
  const base = addItem(room(2400, 1800), SAMPLE[0], 'own1').design;
  add('existing toilet is kept and not added again', base, SAMPLE, CATS);
}
add('no categories: product order wins', room(2400, 1800), SAMPLE, []);
add('displayOrder reversed', room(2400, 1800), SAMPLE, CATS.map((c, i) => ({ ...c, displayOrder: 10 - i })));
add('unplaceable products are skipped', room(2400, 1800), [p('NOSIZE', 'toilets', [null, 380, 780]), p('ZERO', 'basins', [0, 460, 850]), ...SAMPLE.slice(3)], CATS);
add('nothing in the catalogue', room(2400, 1800), [], CATS);
add('mirror only, no host', room(2400, 1800), [SAMPLE[3]], CATS);
add('narrow room', room(1000, 3000), SAMPLE, CATS);

writeFileSync(process.argv[2], JSON.stringify({ _source: 'generated from service_frontend/lib/planner3d/suggest.ts (the reference); both suites must match', cases }, null, 1) + '\n');
console.log(cases.map((c) => `${c.name}: +${c.expected.addedIds.length} left ${c.expected.leftOut.join(',')}`).join('\n'));
