/**
 * Partner-keys service - the boundary the Partner keys sections of the Client
 * apps screen talk to.
 *
 *   GET   /omnichannel/partner-keys               (partner_keys.manage)
 *   POST  /omnichannel/partner-keys               (partner_keys.manage)
 *   PATCH /omnichannel/partner-keys/{id}          (partner_keys.manage)
 *   POST  /omnichannel/partner-keys/{id}/revoke   (partner_keys.manage)
 */
import type {
  CreatePartnerKeyInput,
  MintPartnerKeyResult,
  PartnerKey,
} from '@/types/omnichannel';
import { realPartnerKeysService } from './partner-keys-service.real';

export interface PartnerKeysService {
  /** All of the tenant's partner keys, masked, newest first. */
  list(): Promise<PartnerKey[]>;
  /** Returns the ONE-TIME full plaintext key. */
  mint(input: CreatePartnerKeyInput): Promise<MintPartnerKeyResult>;
  /** Replaces the whole allow-list ([] clears it). */
  setReturnOrigins(id: string, origins: string[]): Promise<PartnerKey>;
  revoke(id: string): Promise<PartnerKey>;
}

export const partnerKeysService: PartnerKeysService = realPartnerKeysService;
