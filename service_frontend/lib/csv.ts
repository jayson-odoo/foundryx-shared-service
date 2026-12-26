/**
 * Shared CSV building (code-review consolidation, extends BL-048e/BL-063h) -
 * one escaping definition for every client-side exporter.
 */

/** A cell that starts like this runs as a formula in Excel (F15). */
const FORMULA_START = /^[=+\-@\t\r]/;
/** A plain negative number is a value, not a formula. */
const PLAIN_NEGATIVE_NUMBER = /^-[0-9]+(\.[0-9]+)?$/;

/** Same rule as the backend's `sanitize_cell` (`app/import_engine/sanitize.py`). */
function asText(text: string): string {
  return FORMULA_START.test(text) && !PLAIN_NEGATIVE_NUMBER.test(text) ? `'${text}` : text;
}

export function csvEscape(cell: string | number | null | undefined): string {
  const text = asText(cell == null ? '' : String(cell));
  return `"${text.replaceAll('"', '""')}"`;
}

export function toCsv(
  header: string[],
  rows: (string | number | null | undefined)[][],
): string {
  return [header, ...rows]
    .map((row) => row.map(csvEscape).join(','))
    .join('\n');
}
