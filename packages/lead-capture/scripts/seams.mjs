// Dashboard modules the shared pieces import, and what the published package
// has in their place (src/host/README.md).
export const SEAMS = {
  '@/hooks/use-can': 'use-can.ts',
  '@/hooks/use-datetime': 'use-datetime.ts',
  '@/services/pending-actions-service': 'pending-actions.ts',
  '@/services/preferences-service': 'preferences.ts',
  '@/providers/import-activity-provider': 'off.ts',
  '@/components/platform/page-header': 'off.ts',
  '@/components/fx/list/fx-resource-list': 'off.ts',
  'next-themes': 'off.ts',
  'next/navigation': 'navigation.ts',
  'next/link': 'link.tsx',
};
