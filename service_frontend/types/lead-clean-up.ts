/** The company's rule for deleting old lead data (`GET /clean-up`). */
export interface LeadCleanUp {
  enabled: boolean;
  days: number;
  /** Delivered leads the next daily run deletes. */
  due: number;
  /** Leads just as old that were not delivered: never deleted. */
  undelivered: number;
}

/** Keep in step with `CLEAN_UP_MIN_DAYS` / `CLEAN_UP_MAX_DAYS` in the backend schemas. */
export const LEAD_CLEAN_UP_MIN_DAYS = 30;
export const LEAD_CLEAN_UP_MAX_DAYS = 3650;
