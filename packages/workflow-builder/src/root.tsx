import { useMemo, useState, type ReactNode } from 'react';
import { BuilderAdapterProvider, type BuilderAdapter } from '@/components/platform/workflow-canvas/builder-adapter';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { PortalContainerProvider } from '@/components/ui/portal-container';
import type { WorkflowBuilderAdapter } from './types';

/** The class every rule of the package stylesheet hangs from. */
export const ROOT_CLASS = 'fx-wfb';

/**
 * The scope of the builder. The stylesheet applies only below this element,
 * and the builder's dialogs and popovers render into it instead of the page
 * body, so nothing the builder draws is styled by, or restyles, the host.
 */
export function BuilderRoot({
  adapter,
  className,
  children,
}: {
  adapter: WorkflowBuilderAdapter;
  className?: string;
  children: ReactNode;
}) {
  const [container, setContainer] = useState<HTMLElement | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // The canvas reports refused actions through the adapter; the package shows
  // them in its own alert, so the host mounts no toaster for it.
  const withNotice = useMemo<BuilderAdapter>(() => ({ ...adapter, notifyError: setNotice }), [adapter]);
  return (
    <div ref={setContainer} className={className ? `${ROOT_CLASS} ${className}` : ROOT_CLASS}>
      <PortalContainerProvider value={container}>
        <BuilderAdapterProvider adapter={withNotice}>
          {notice && (
            <Alert variant="destructive" className="mb-3" role="alert" close onClose={() => setNotice(null)}>
              <AlertDescription>{notice}</AlertDescription>
            </Alert>
          )}
          {children}
        </BuilderAdapterProvider>
      </PortalContainerProvider>
    </div>
  );
}
