/** Every list column that shows a date and time is wide enough to read it (F1029).
 * "24/12/2026, 11:45 pm" measures up to 169 px and a cell has 32 px of padding. */
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
import { describe, expect, it } from 'vitest';

const DATE_TIME_COLUMN_MIN = 210;
/** What the table gives a column that sets no size. */
const DEFAULT_SIZE = 150;
const FORMATTER = /\w*DateTime\(/;

function narrowColumns(file: string, text: string): { found: number; narrow: string[] } {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  // Local helpers (`const when = (iso) => formatDateTime(iso)`), and helpers of helpers, count too.
  let shows = FORMATTER;
  const names = new Set<string>();
  const collect = (node: ts.Node): void => {
    const helper = ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer
      && ts.isArrowFunction(node.initializer) ? node.initializer
      : ts.isFunctionDeclaration(node) ? node : undefined;
    const name = ts.isVariableDeclaration(node) || ts.isFunctionDeclaration(node) ? node.name?.getText() : undefined;
    if (helper && name && shows.test(helper.getText())) {
      names.add(name);
      shows = new RegExp([FORMATTER.source, ...Array.from(names, (n) => `\\b${n}\\(`)].join('|'));
    }
    ts.forEachChild(node, collect);
  };
  collect(source);
  const result = { found: 0, narrow: [] as string[] };
  const check = (column: ts.Node, size: ts.Node | undefined): void => {
    if ((size && !ts.isNumericLiteral(size)) || !shows.test(column.getText())) return;
    result.found += 1;
    const width = size ? Number(size.getText()) : DEFAULT_SIZE;
    if (width >= DATE_TIME_COLUMN_MIN) return;
    const line = source.getLineAndCharacterOfPosition((size ?? column).getStart()).line + 1;
    result.narrow.push(`${file}:${line} (${width})`);
  };
  const visit = (node: ts.Node): void => {
    if (ts.isObjectLiteralExpression(node)) {
      const named = (name: string) => node.properties.find((p) => p.name?.getText() === name);
      const size = named('size');
      // `size,` (a passed-in width) is checked where it is passed.
      if (named('cell') && !(size && ts.isShorthandPropertyAssignment(size))) {
        check(node, size && ts.isPropertyAssignment(size) ? size.initializer : undefined);
      }
    }
    // `col('at', 'Time', 210, cell)`
    if (ts.isCallExpression(node) && node.expression.getText() === 'col') check(node, node.arguments[2]);
    ts.forEachChild(node, visit);
  };
  visit(source);
  return result;
}

describe('date and time columns', () => {
  it('sees a narrow column, also through a local helper', () => {
    const text = `const when = (v) => formatDateTime(v);
      function range(v) { return when(v) + when(v); }
      const columns = [{ id: 'a', cell: () => range(1), size: 180 }, { id: 'b', cell: () => 'x', size: 90 }];
      col('at', 'Time', 170, () => when(1));
      const more = [{ id: 'c', cell: () => when(1) }];`;
    expect(narrowColumns('x.tsx', text)).toEqual({
      found: 3, narrow: ['x.tsx:3 (180)', 'x.tsx:4 (170)', 'x.tsx:5 (150)'],
    });
  });

  it('are all wide enough', () => {
    const files = execFileSync('git', ['ls-files', 'app', 'components', '../packages'], { encoding: 'utf8' })
      .split('\n')
      .filter((f) => /\.tsx?$/.test(f) && !/\.test\./.test(f));
    const results = files
      .map((f) => [f, readFileSync(f, 'utf8')] as const)
      .filter(([, text]) => FORMATTER.test(text))
      .map(([f, text]) => narrowColumns(f, text));
    expect(results.reduce((n, r) => n + r.found, 0)).toBeGreaterThan(50);
    expect(results.flatMap((r) => r.narrow)).toEqual([]);
  });

  // 1280 minus the sidebar (280) and the page padding (48): past this the last
  // column (the capture switch, the "..." menu) leaves the screen.
  it.each([
    'app/(protected)/meetings/my-meetings/use-upcoming-events-list-config.tsx',
    '../packages/lead-capture/src/delivery/use-receiver-list.tsx',
    'app/(protected)/planner3d/receivers/components/use-planner3d-receiver-list.tsx',
    'app/(protected)/planner3d/keys/components/use-planner3d-key-list.tsx',
  ])('%s still fits a 1280 px screen', (file) => {
    const sizes = Array.from(readFileSync(file, 'utf8').matchAll(/\bsize: (\d+)/g), (m) => Number(m[1]));
    expect(sizes.length).toBeGreaterThan(4);
    expect(sizes.reduce((a, b) => a + b, 0)).toBeLessThanOrEqual(952);
  });

  // Too wide to fit: the row "..." menu is pinned to the right edge instead.
  it.each([
    'app/(protected)/planner3d/jobs/components/use-planner3d-job-list.tsx',
    'app/(protected)/omnichannel/settings/client-apps/components/use-partner-key-list.tsx',
    'app/(protected)/settings/ai/components/use-skills-list-config.tsx',
    'app/(protected)/feedback/embed-connections/use-embed-connections-list-config.tsx',
    '../packages/lead-capture/src/sources/use-sources-list-config.tsx',
  ])('%s keeps its row menu on the screen', (file) => {
    expect(readFileSync(file, 'utf8')).toMatch(/\bpinRowActions: true\b/);
  });
});
