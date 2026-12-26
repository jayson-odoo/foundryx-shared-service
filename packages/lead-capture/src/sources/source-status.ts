import type { StatusRegistry } from '@/components/platform/status-badge';
import type { DeliveryStatus } from '../types/lead-capture-sources';

export const DELIVERY_STATUS_REGISTRY: StatusRegistry<DeliveryStatus> = {
  PENDING: { label: 'Sending', tone: 'warning' },
  SUCCESS: { label: 'Delivered', tone: 'success' },
  FAILED: { label: 'Failed', tone: 'destructive' },
};

export const PLATFORM_LABELS: Record<string, string> = {
  facebook: 'Facebook',
  google: 'Google Ads',
  google_forms: 'Google Forms',
};
