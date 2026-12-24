import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { BuilderAdapterProvider, type BuilderAdapter } from '@/components/platform/workflow-canvas/builder-adapter';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { PortalContainerProvider } from '@/components/ui/portal-container';
import { TooltipProvider } from '@/components/ui/tooltip';
import type { WorkflowBuilderAdapter } from './types';

/** The class every rule of the package stylesheet hangs from. */
export const ROOT_CLASS = 'fx-wfb';

/** Copies the theme a host set on a wrapper between the page body and the
 * builder (a `dark` class, the Foundryx `data-fx*` switches) onto the overlay
 * layer, which sits outside that wrapper. */
function mirrorTheme(root: HTMLElement, layer: HTMLElement, className: string) {
  let dark = false;
  const fx: Record<string, string> = {};
  for (let a: HTMLElement | null = root; a && a !== document.body; a = a.parentElement) {
    if (a.classList.contains('dark')) dark = true;
    for (const attr of Array.from(a.attributes)) {
      if (attr.name.startsWith('data-fx') && !(attr.name in fx)) fx[attr.name] = attr.value;
    }
  }
  layer.className = [ROOT_CLASS, className, dark ? 'dark' : ''].filter(Boolean).join(' ');
  for (const attr of Array.from(layer.attributes)) {
    if (attr.name.startsWith('data-fx') && !(attr.name in fx)) layer.removeAttribute(attr.name);
  }
  for (const [name, value] of Object.entries(fx)) layer.setAttribute(name, value);
}

/**
 * The scope of the builder. The stylesheet applies only below this element
 * and below a second `.fx-wfb` element on the page body, where the builder's
 * dialogs and popovers render, so nothing the builder draws is styled by, or
 * restyles, the host.
 *
 * Overlays leave the builder's own tree because any host ancestor that is a
 * containing block for fixed-position content moves them away from what
 * floating-ui measured. Safari still treats a `container-type` element as
 * one (WebKit bug 277122; Chrome dropped it) and floating-ui 1.8 does not
 * check `container-type`, so inside EcoHub's page area (`container: fx-page /
 * inline-size`) a dropdown could open away from its field. On the body no
 * host ancestor can do that.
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
  const rootRef = useRef<HTMLDivElement>(null);
  const [container, setContainer] = useState<HTMLElement | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  useEffect(() => {
    const layer = document.createElement('div');
    layer.setAttribute('data-wfb-layer', '');
    document.body.appendChild(layer);
    setContainer(layer);
    return () => {
      layer.remove();
      setContainer(null);
    };
  }, []);
  useEffect(() => {
    const root = rootRef.current;
    if (!root || !container) return;
    const sync = () => mirrorTheme(root, container, className ?? '');
    sync();
    const watch = new MutationObserver(sync);
    for (let a: HTMLElement | null = root.parentElement; a && a !== document.body; a = a.parentElement) {
      watch.observe(a, { attributes: true });
    }
    return () => watch.disconnect();
  }, [container, className]);
  // The canvas reports refused actions through the adapter; the package shows
  // them in its own alert, so the host mounts no toaster for it.
  const withNotice = useMemo<BuilderAdapter>(() => ({ ...adapter, notifyError: setNotice }), [adapter]);
  return (
    <div ref={rootRef} className={className ? `${ROOT_CLASS} ${className}` : ROOT_CLASS}>
      <PortalContainerProvider value={container}>
        {/* The condition editor's buttons carry tooltips, which throw with
            no provider above them; a host need not mount one. The delays are
            the dashboard's own. */}
        <TooltipProvider delayDuration={700} skipDelayDuration={300}>
          <BuilderAdapterProvider adapter={withNotice}>
            {notice && (
              <Alert variant="destructive" className="mb-3" role="alert" close onClose={() => setNotice(null)}>
                <AlertDescription>{notice}</AlertDescription>
              </Alert>
            )}
            {children}
          </BuilderAdapterProvider>
        </TooltipProvider>
      </PortalContainerProvider>
    </div>
  );
}
