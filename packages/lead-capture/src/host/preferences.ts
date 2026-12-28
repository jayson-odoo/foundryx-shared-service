/** Column order, width and visibility, kept in this browser. */
import type { PreferencesService } from '@/services/preferences-service';
import type { ViewPreferences } from '@/types/resource';

const keyOf = (viewKey: string) => `foundryx-lead-capture:${viewKey}`;

export const preferencesService: PreferencesService = {
  async get(viewKey) {
    try {
      const raw = window.localStorage.getItem(keyOf(viewKey));
      return raw ? (JSON.parse(raw) as ViewPreferences) : null;
    } catch {
      return null;
    }
  },
  async save(viewKey, prefs) {
    try {
      window.localStorage.setItem(keyOf(viewKey), JSON.stringify(prefs));
    } catch {
      /* storage blocked: the choice lasts until a reload */
    }
  },
};
