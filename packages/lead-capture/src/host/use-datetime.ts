import { useMemo } from 'react';
import type { UseDatetimeReturn } from '@/hooks/use-datetime';
import {
  browserTimeZone,
  dateKey,
  formatDmyDate,
  formatDmyDateTime,
  formatFxDayLine,
  formatFxRelative,
  formatFxZoneLine,
  formatTime,
  parseUtc,
} from '@/lib/datetime';
import { useHost } from './host-context';

/** Dates in the host's language and time zone; day/month/year without a language. */
export function useDatetime(): UseDatetimeReturn {
  const { language, timeZone: wanted } = useHost();
  return useMemo(() => {
    const timeZone = wanted ?? browserTimeZone();
    const opts = { timeZone };
    const inLanguage = (iso: string | null | undefined, style: Intl.DateTimeFormatOptions) => {
      const date = parseUtc(iso);
      return date ? new Intl.DateTimeFormat(language, { ...style, timeZone }).format(date) : '-';
    };
    const day = (iso: string | null | undefined) =>
      language ? inLanguage(iso, { dateStyle: 'short' }) : formatDmyDate(dateKey(iso, opts));
    const moment = (iso: string | null | undefined) =>
      language ? inLanguage(iso, { dateStyle: 'short', timeStyle: 'short' }) : formatDmyDateTime(iso, opts);
    return {
      timeZone,
      formatDate: day,
      formatDmyDate: day,
      formatDateTime: moment,
      formatDmyDateTime: moment,
      formatTime: (iso) => (language ? inLanguage(iso, { timeStyle: 'short' }) : formatTime(iso, opts)),
      formatRelative: (iso) => formatFxRelative(iso, opts),
      formatDayLine: (iso) => formatFxDayLine(iso, opts),
      zoneLine: formatFxZoneLine(timeZone),
    };
  }, [language, wanted]);
}
