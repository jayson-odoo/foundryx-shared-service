import { useEffect, useLayoutEffect, useMemo, useState } from 'react';
import { PortalContainerProvider } from '@/components/ui/portal-container';
import { Toaster } from '@/components/ui/sonner';
import { TooltipProvider } from '@/components/ui/tooltip';
import { cn } from '@/lib/utils';
import type { ShellProps } from '../shell';
import { HostContext } from './host-context';
import { setPendingAdapter } from './pending-actions';

/** The class every rule of the package stylesheet hangs from. */
export const ROOT_CLASS = 'fx-lcp';

/** Two screens on one page share the notices; only the first draws them. */
const toasterOwners: symbol[] = [];
const listeners = new Set<() => void>();

function useOwnsToaster(): boolean {
  const [id] = useState(() => Symbol('toaster'));
  const [owns, setOwns] = useState(false);
  useEffect(() => {
    const update = () => setOwns(toasterOwners[0] === id);
    toasterOwners.push(id);
    listeners.add(update);
    update();
    return () => {
      listeners.delete(update);
      toasterOwners.splice(toasterOwners.indexOf(id), 1);
      listeners.forEach((tell) => tell());
    };
  }, [id]);
  return owns;
}

/** The scope of the package: its styles apply only below this element, and its
 * dialogs, popovers and notices render inside it, never in the host's body. */
export function Shell({ adapter, access, language, timeZone, className, children }: ShellProps) {
  const [container, setContainer] = useState<HTMLElement | null>(null);
  const ownsToaster = useOwnsToaster();
  const host = useMemo(() => ({ access, language, timeZone }), [access, language, timeZone]);
  useLayoutEffect(() => setPendingAdapter(adapter), [adapter]);
  return (
    <div ref={setContainer} className={cn(ROOT_CLASS, 'text-foreground', className)}>
      <PortalContainerProvider value={container}>
        <HostContext.Provider value={host}>
          {/* A text that does not fit shows itself in a tooltip, which throws without this. */}
          <TooltipProvider delayDuration={700} skipDelayDuration={300}>
            {children}
          </TooltipProvider>
          {ownsToaster ? <Toaster /> : null}
        </HostContext.Provider>
      </PortalContainerProvider>
    </div>
  );
}
