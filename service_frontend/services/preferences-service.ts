/**
 * View-preferences service - per-user column prefs (order/width/visibility) by
 * view_key, persisted to the backend `user_view_preferences` table via
 * GET/PATCH /me/preferences/{view_key}. Failures degrade silently (prefs are
 * non-critical UX). An embedded page has a guest of the host's site, not a
 * user: it has no saved settings, so nothing is asked for (F74).
 */
import { apiFetch } from '@/lib/api-client';
import { isEmbedRuntime } from '@/lib/embed-auth-store';
import type { ViewPreferences } from '@/types/resource';

export interface PreferencesService {
  get(viewKey: string): Promise<ViewPreferences | null>;
  save(viewKey: string, prefs: ViewPreferences): Promise<void>;
}

export const preferencesService: PreferencesService = {
  async get(viewKey) {
    if (isEmbedRuntime()) return null;
    try {
      return await apiFetch<ViewPreferences | null>(`/me/preferences/${viewKey}`);
    } catch {
      return null;
    }
  },
  async save(viewKey, prefs) {
    if (isEmbedRuntime()) return;
    try {
      await apiFetch<ViewPreferences>(`/me/preferences/${viewKey}`, {
        method: 'PATCH',
        body: JSON.stringify(prefs),
      });
    } catch {
      // non-fatal - prefs are best-effort
    }
  },
};
