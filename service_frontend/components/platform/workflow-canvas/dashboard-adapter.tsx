'use client';

import { useMemo, type ReactNode } from 'react';
import { toast } from '@/lib/toast';
import { useDatetime } from '@/hooks/use-datetime';
import { useInstalledModules } from '@/hooks/use-app-store';
import { templateEngineService } from '@/services/template-service';
import { workflowFileService } from '@/services/workflow-file-service';
import { workflowSecretService } from '@/services/workflow-secret-service';
import { workflowService } from '@/services/workflow-service';
import { BuilderAdapterProvider, type BuilderAdapter } from './builder-adapter';

/** The shared service's own adapter: the dashboard's services, installed
 * modules and the signed-in user's time zone. */
export function DashboardBuilderAdapter({ children }: { children: ReactNode }) {
  const { isActive } = useInstalledModules();
  const { formatDateTime } = useDatetime();
  const adapter = useMemo<BuilderAdapter>(
    () => ({
      workflows: workflowService,
      templates: templateEngineService,
      files: workflowFileService,
      secrets: workflowSecretService,
      isModuleActive: isActive,
      notifyError: (message) => {
        toast.error(message);
      },
      formatDateTime,
    }),
    [isActive, formatDateTime],
  );
  return <BuilderAdapterProvider adapter={adapter}>{children}</BuilderAdapterProvider>;
}
