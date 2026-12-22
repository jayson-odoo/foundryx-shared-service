/** Price text for the planner: a positive list price, else "-" (owner rule: never a made-up 0). */
export function priceText(amount: string | null, currency: string | null): string {
  const value = amount === null ? Number.NaN : Number(amount);
  if (!Number.isFinite(value) || value <= 0) return '-';
  const number = new Intl.NumberFormat('en-GB', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value);
  return currency ? `${currency} ${number}` : number;
}

/** Total of the priced lines (one currency); "-" when nothing is priced or currencies differ. */
export function totalText(lines: { amount: string | null; currency: string | null }[]): string {
  const priced = lines.filter((l) => l.amount !== null && Number(l.amount) > 0);
  if (priced.length === 0) return '-';
  const currencies = new Set(priced.map((l) => l.currency ?? ''));
  if (currencies.size > 1) return '-';
  const sum = priced.reduce((acc, l) => acc + Math.round(Number(l.amount) * 100), 0) / 100;
  return priceText(sum.toFixed(2), priced[0].currency);
}
