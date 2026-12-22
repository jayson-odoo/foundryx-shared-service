import type { PartnerKeyStatus } from '@/types/omnichannel';
import type { StatusRegistry } from '@/components/platform/status-badge';

export const PARTNER_KEY_STATUS_REGISTRY: StatusRegistry<PartnerKeyStatus> = {
  ACTIVE: { label: 'Active', tone: 'success' },
  REVOKED: { label: 'Revoked', tone: 'secondary' },
};
