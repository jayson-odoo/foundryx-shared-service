import type { Metadata } from 'next';
import { PlannerApp } from '@/components/planner3d-public/planner-app';

// `absolute`: the root layout's title template would add the platform's name (white-label rule).
export const metadata: Metadata = { title: { absolute: 'Bathroom planner' }, robots: { index: false, follow: false } };

/**
 * Public bathroom planner (PLANNER-3D-PUBLIC-S1, contract 7.1): no sign-in.
 * The company code is only ever in the URL; the page names the company by its display name.
 */
export default async function PublicPlannerPage({
  params,
  searchParams,
}: {
  params: Promise<{ company: string }>;
  searchParams: Promise<{ design?: string | string[]; ref?: string | string[] }>;
}) {
  const { company } = await params;
  const query = await searchParams;
  const one = (v: string | string[] | undefined) => (typeof v === 'string' ? v : null);
  return <PlannerApp company={company} designId={one(query.design)} plannerRef={one(query.ref)} />;
}
