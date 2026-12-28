import { apiFetch } from '@/lib/api-client';
import type { SavedWorkflowSecret } from '@/types/workflows';

/** Secret headers of the HTTP request step (ecohub-nextjs #1486). Write-only. */
export const workflowSecretService = {
  create(input: { value: string; host: string }): Promise<SavedWorkflowSecret> {
    return apiFetch<SavedWorkflowSecret>('/workflows/secrets', {
      method: 'POST',
      body: JSON.stringify(input),
    });
  },
  replace(secretId: string, input: { value: string; host: string }): Promise<SavedWorkflowSecret> {
    return apiFetch<SavedWorkflowSecret>(`/workflows/secrets/${encodeURIComponent(secretId)}`, {
      method: 'PUT',
      body: JSON.stringify(input),
    });
  },
  readableTokens(): Promise<{ id: string; name: string }[]> {
    return apiFetch<{ id: string; name: string }[]>('/workflows/readable-tokens');
  },
};
