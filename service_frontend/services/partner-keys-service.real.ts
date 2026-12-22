import type {
  CreatePartnerKeyInput,
  MintPartnerKeyResult,
  PartnerKey,
} from '@/types/omnichannel';
import { apiFetch } from '@/lib/api-client';
import type { PartnerKeysService } from './partner-keys-service';

interface PartnerKeyListResponse {
  data: PartnerKey[];
}

export const realPartnerKeysService: PartnerKeysService = {
  async list() {
    const res = await apiFetch<PartnerKeyListResponse>(
      '/omnichannel/partner-keys',
    );
    return res.data;
  },

  async mint(input: CreatePartnerKeyInput) {
    return apiFetch<MintPartnerKeyResult>('/omnichannel/partner-keys', {
      method: 'POST',
      body: JSON.stringify(input),
    });
  },

  async setReturnOrigins(id, origins) {
    return apiFetch<PartnerKey>(`/omnichannel/partner-keys/${id}`, {
      method: 'PATCH',
      body: JSON.stringify({ allowedReturnOrigins: origins }),
    });
  },

  async revoke(id) {
    return apiFetch<PartnerKey>(`/omnichannel/partner-keys/${id}/revoke`, {
      method: 'POST',
    });
  },
};
