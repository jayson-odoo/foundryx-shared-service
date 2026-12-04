/**
 * Public bathroom planner service boundary (PLANNER-3D-PUBLIC-S1). Pre-auth:
 * no session, no Bearer (`publicFetch`). The company code rides in the path
 * (contract 7.1); unknown code, switch off or module off = a uniform 404,
 * surfaced as `null` from `config` (no enumeration).
 */
import type {
  PlannerCatalogue,
  PlannerEditKey,
  PlannerPublicConfig,
  PlannerSaveInput,
  PlannerSaveResult,
  PlannerSharedDesign,
} from '@/types/planner3d-public';
import { realPlannerPublicService } from './planner-public-service.real';

export interface PlannerPublicService {
  /** `null` = the page does not exist (uniform not-found). */
  config(company: string): Promise<PlannerPublicConfig | null>;
  /** Placeable products (approved model + three sizes) and their categories. */
  catalogue(company: string): Promise<PlannerCatalogue>;
  /** Save (new when `edit` is null, else save again with the edit token). Never throws. */
  saveDesign(company: string, input: PlannerSaveInput, edit: PlannerEditKey | null): Promise<PlannerSaveResult>;
  /** A saved design for its share link; `null` = not found. */
  design(company: string, designId: string): Promise<PlannerSharedDesign | null>;
}

export const plannerPublicService: PlannerPublicService = realPlannerPublicService;
