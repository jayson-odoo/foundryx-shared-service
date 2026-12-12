/**
 * Parity goldens for the Python port of "Suggest a layout" (SS-STUDIO-ADAPTER-S4, G2).
 * The fixture lives with the backend (its CI image builds from service_backend/ only) and is checked by
 * service_backend/tests/test_planner3d_studio_suggest.py too: a change to suggest.ts or room.ts that moves
 * a layout fails here until the fixture (and the Python port) follow.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { Design } from './room';
import { suggestLayout, type SuggestCategory, type SuggestProduct } from './suggest';

interface ParityCase {
  name: string;
  input: { design: Design; products: SuggestProduct[]; categories: SuggestCategory[] };
  expected: { design: Design; addedIds: string[]; leftOut: string[] };
}

const FIXTURE = resolve(__dirname, '../../../service_backend/tests/fixtures/planner3d_suggest_parity.json');
const CASES: ParityCase[] = JSON.parse(readFileSync(FIXTURE, 'utf8')).cases;

describe('suggestLayout parity goldens', () => {
  it.each(CASES.map((c) => [c.name, c] as const))('%s', (_name, c) => {
    let n = 0;
    const out = suggestLayout(c.input.design, c.input.products, c.input.categories, () => `s${++n}`);
    expect({ design: out.design, addedIds: out.addedIds, leftOut: out.leftOut }).toEqual(c.expected);
  });
});
