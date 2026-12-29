import { apiFetch } from '@/lib/api-client';
import type { UploadedWorkflowFile } from '@/types/workflows';

/** Files a Send message step sends (ecohub-nextjs #1477). */
export const workflowFileService = {
  upload(file: File): Promise<UploadedWorkflowFile> {
    const body = new FormData();
    body.append('file', file);
    return apiFetch<UploadedWorkflowFile>('/omnichannel/workflow-files', { method: 'POST', body });
  },
};
