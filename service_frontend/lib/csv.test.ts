import { describe, expect, it } from 'vitest';
import { csvEscape, toCsv } from './csv';

/**
 * F15: a cell typed by an outsider must never run as a formula in Excel. Same
 * rule and same examples as the backend's `sanitize_cell`
 * (`service_backend/tests/test_foss26_file_outputs.py`).
 */
describe('csvEscape', () => {
  it.each(['=1+1', '+1+1', '-1+1', '@SUM(A1)', '\t=1', '\r=1', '-', '-.5', '-1e3', '-5\n=1+1'])(
    'writes %j as text, not as a formula',
    (value) => {
      expect(csvEscape(value)).toBe(`"'${value}"`);
    },
  );

  it('guards a formula that also needs quoting', () => {
    expect(csvEscape('=HYPERLINK("http://x.test","Open")')).toBe(
      '"\'=HYPERLINK(""http://x.test"",""Open"")"',
    );
  });

  it.each([
    ['-5', '"-5"'],
    ['-12.50', '"-12.50"'],
    [-3, '"-3"'],
    [0, '"0"'],
    ['2026-12-21', '"2026-12-21"'],
    ['a=b', '"a=b"'],
    ['say "hi"', '"say ""hi"""'],
    ['', '""'],
    [null, '""'],
    [undefined, '""'],
  ])('leaves %j as it is', (value, expected) => {
    expect(csvEscape(value)).toBe(expected);
  });
});

describe('toCsv', () => {
  it('guards the header as well as the rows', () => {
    expect(toCsv(['=A1', 'Name'], [['x', '@y']])).toBe('"\'=A1","Name"\n"x","\'@y"');
  });
});
