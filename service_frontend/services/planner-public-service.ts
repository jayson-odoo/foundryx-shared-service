/**
 * Public bathroom planner service boundary (PLANNER-3D-PUBLIC-S1). Pre-auth:
 * no session, no Bearer (`publicFetch`). The company code rides in the path
 * (contract 7.1); unknown code, switch off or module off = a uniform 404,
 * surfaced as `null` from `config` (no enumeration).
 */
import type { PlannerCatalogue, PlannerPublicConfig } from '@/types/planner3d-public';
import { realPlannerPublicService } from './planner-public-service.real';

export interface PlannerPublicService {
  /** `null` = the page does not exist (uniform not-found). */
  config(company: string): Promise<PlannerPublicConfig | null>;
  /** Placeable products (approved model + three sizes) and their categories. */
  catalogue(company: string): Promise<PlannerCatalogue>;
}

export const plannerPublicService: PlannerPublicService = realPlannerPublicService;
