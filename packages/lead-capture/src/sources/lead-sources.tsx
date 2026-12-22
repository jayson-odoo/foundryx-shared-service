'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import { Button } from '@/components/ui/button';
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { ResourceList } from '@/components/platform/resource-list';
import { toast } from '@/lib/toast';
import { LeadCaptureRoot, useLeadCapture } from '../context';
import { useLeadConnect } from '../hooks/use-lead-connect';
import type { HostSourceKind, LeadCaptureProps, LeadSourcesProps } from '../types';
import { useSourcesListConfig } from './use-sources-list-config';

type OwnProps = Omit<LeadSourcesProps, keyof LeadCaptureProps>;

const NO_KINDS: HostSourceKind[] = [];

/** Lead Capture > Sources (plan 64 AC-64-05). */
export function LeadSources({
  hostKinds,
  onOpenSource,
  sourceHref,
  onMapFields,
  allowDisconnect,
  ...props
}: LeadSourcesProps) {
  return (
    <LeadCaptureRoot {...props} title={(words) => words.sourcesTitle}>
      <Sources {...{ hostKinds, onOpenSource, sourceHref, onMapFields, allowDisconnect }} />
    </LeadCaptureRoot>
  );
}

function Sources({ hostKinds = NO_KINDS, ...options }: OwnProps) {
  const { adapter, words } = useLeadCapture();
  const [version, setVersion] = useState(0);
  const [choosing, setChoosing] = useState(false);
  const [creating, setCreating] = useState<HostSourceKind | null>(null);
  const reload = useCallback(() => setVersion((v) => v + 1), []);

  const { open, error } = useLeadConnect(adapter, reload, words.openSetupFailed);
  useEffect(() => {
    if (error) toast.error(error);
  }, [error]);
  const openWizard = useCallback((sourceId?: string) => void open({ sourceId }), [open]);

  const hasKinds = hostKinds.length > 0;
  const onCreate = useCallback(() => (hasKinds ? setChoosing(true) : openWizard()), [hasKinds, openWizard]);
  const config = useSourcesListConfig({ ...options, hostKinds, openWizard, onCreate });

  const chooseKind = (kind: HostSourceKind) => {
    setChoosing(false);
    if ('open' in kind.create) kind.create.open();
    else setCreating(kind);
  };
  const createForm = useMemo(() => {
    if (!creating || !('render' in creating.create)) return null;
    return creating.create.render({
      done: () => {
        setCreating(null);
        reload();
      },
      cancel: () => setCreating(null),
    });
  }, [creating, reload]);

  return (
    <>
      {/* Create sits on the grid's toolbar row (standing rule): the page
          owns the header, the list renders without its own. */}
      <ResourceList key={version} config={config} hideHeader />

      <Dialog open={choosing} onOpenChange={setChoosing}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>{words.create}</DialogTitle>
          </DialogHeader>
          <DialogBody className="flex flex-col gap-2">
            <Button
              variant="outline"
              className="justify-start"
              onClick={() => {
                setChoosing(false);
                openWizard();
              }}
            >
              {words.connectChannel}
            </Button>
            {hostKinds.map((kind) => (
              <Button key={kind.key} variant="outline" className="justify-start" onClick={() => chooseKind(kind)}>
                {kind.icon ? <kind.icon className="size-4" /> : null}
                {kind.label}
              </Button>
            ))}
          </DialogBody>
        </DialogContent>
      </Dialog>

      <Dialog open={creating !== null} onOpenChange={(next) => !next && setCreating(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{creating?.label}</DialogTitle>
          </DialogHeader>
          <DialogBody>{createForm}</DialogBody>
        </DialogContent>
      </Dialog>
    </>
  );
}
