/**
 * Save lines and form checks for the public planner (PLANNER-3D-PUB-S3). Lines carry
 * product codes and quantities only (never a price, contract 5.5); the priced list on
 * screen is built from the live catalogue.
 */
import type { PlannerPerson, PlannerProduct, PlannerSaveLine } from '@/types/planner3d-public';
import type { Design } from './room';

export interface RoomLine {
  code: string;
  name: string;
  quantity: number;
  firstId: string;
  amount: string | null;
  currency: string | null;
  available: boolean;
}

/** One line per product with its quantity, in room order, priced from the live catalogue. */
export function roomLines(design: Design, byCode: Map<string, PlannerProduct>): RoomLine[] {
  const out = new Map<string, RoomLine>();
  for (const item of design.items) {
    const line = out.get(item.code);
    if (line) {
      line.quantity += 1;
      continue;
    }
    const product = byCode.get(item.code);
    out.set(item.code, {
      code: item.code,
      name: product?.name ?? 'No longer available',
      quantity: 1,
      firstId: item.id,
      amount: product?.listPrice ?? null,
      currency: product?.currency ?? null,
      available: Boolean(product),
    });
  }
  return Array.from(out.values());
}

/** The Save body's lines: codes and quantities only. */
export function designLines(design: Design): PlannerSaveLine[] {
  const out = new Map<string, PlannerSaveLine>();
  for (const item of design.items) {
    const line = out.get(item.code);
    if (line) line.quantity += 1;
    else out.set(item.code, { lineId: item.id, productCode: item.code, quantity: 1, zone: null });
  }
  return Array.from(out.values());
}

export type PersonField = 'name' | 'mobile' | 'email' | 'consent';

const EMAIL = /^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s.]{2,}$/;
const MOBILE_CHARS = /^[0-9+\-(). ]+$/;

/** The same checks the server makes (`design_service._clean`), so a refusal shows before sending. */
export function checkPerson(person: { name: string; mobile: string; email: string }, consent: boolean): PersonField[] {
  const bad: PersonField[] = [];
  const name = person.name.trim();
  if (!name || name.length > 200) bad.push('name');
  const mobile = person.mobile.trim();
  const digits = mobile.replace(/\D/g, '').length;
  if (!mobile || mobile.length > 32 || !MOBILE_CHARS.test(mobile) || digits < 7 || digits > 15) bad.push('mobile');
  const email = person.email.trim();
  if (email && !EMAIL.test(email)) bad.push('email');
  if (!consent) bad.push('consent');
  return bad;
}

/** The same person as typed before: names and mobiles compared without spaces or case. */
export function samePerson(a: PlannerPerson, b: PlannerPerson): boolean {
  const norm = (v: string) => v.replace(/\s+/g, '').toLowerCase();
  const digits = (v: string) => v.replace(/[^\d+]/g, '');
  return norm(a.name) === norm(b.name) && digits(a.mobile) === digits(b.mobile) && norm(a.email) === norm(b.email);
}
