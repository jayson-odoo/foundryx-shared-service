import { useState, type ReactNode } from 'react';
import { BuilderAdapterProvider } from '@/components/platform/workflow-canvas/builder-adapter';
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
  return (
    <div ref={setContainer} className={className ? `${ROOT_CLASS} ${className}` : ROOT_CLASS}>
      <PortalContainerProvider value={container}>
        <BuilderAdapterProvider adapter={adapter}>{children}</BuilderAdapterProvider>
      </PortalContainerProvider>
    </div>
  );
}
