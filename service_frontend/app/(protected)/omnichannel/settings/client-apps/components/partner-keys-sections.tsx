'use client';

/** One "Partner keys" section per client app on the Client apps screen. Gated by
 * `partner_keys.manage` - without it nothing renders and no route is called. */
import { useCallback, useId, useMemo, useState } from 'react';
import type { ClientApp, PartnerKey } from '@/types/omnichannel';
import { useCan } from '@/hooks/use-can';
import { usePartnerKeys } from '@/hooks/use-partner-keys';
import { Skeleton } from '@/components/ui/skeleton';
import { ResourceList } from '@/components/platform/resource-list';
import { CreatePartnerKeyDialog } from './create-partner-key-dialog';
import { EditPartnerKeyOriginsDialog } from './edit-partner-key-origins-dialog';
import { usePartnerKeyList } from './use-partner-key-list';

interface SectionProps {
  app: ClientApp;
  allKeys: PartnerKey[];
  version: number;
  onCreate: (clientAppId: string) => void;
  onEditOrigins: (key: PartnerKey) => void;
  onRevoke: (id: string) => Promise<void>;
}

function PartnerKeysSection({
  app,
  allKeys,
  version,
  onCreate,
  onEditOrigins,
  onRevoke,
}: SectionProps) {
  const headingId = useId();
  const keys = useMemo(
    () => allKeys.filter((k) => k.clientAppId === app.id),
    [allKeys, app.id],
  );
  const create = useCallback(() => onCreate(app.id), [onCreate, app.id]);
  const config = usePartnerKeyList({
    clientAppId: app.id,
    clientAppName: app.name,
    keys,
    onCreate: create,
    onEditOrigins,
    onRevoke,
  });

  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-2.5">
      <h2 id={headingId} className="break-words text-base font-semibold">
        {app.name} partner keys
      </h2>
      {/* Remounted per load so the client-side fetcher re-reads the keys. */}
      <ResourceList key={version} config={config} hideHeader />
    </section>
  );
}

function PartnerKeys({ apps }: { apps: ClientApp[] }) {
  const { keys, version, error, mint, setReturnOrigins, revoke } =
    usePartnerKeys();

  const [createOpen, setCreateOpen] = useState(false);
  const [createFor, setCreateFor] = useState<string | null>(null);
  const [editOpen, setEditOpen] = useState(false);
  const [editing, setEditing] = useState<PartnerKey | null>(null);

  const onCreate = useCallback((clientAppId: string) => {
    setCreateFor(clientAppId);
    setCreateOpen(true);
  }, []);
  const onEditOrigins = useCallback((key: PartnerKey) => {
    setEditing(key);
    setEditOpen(true);
  }, []);

  if (keys === null) {
    return error ? (
      <p className="mt-5 text-sm text-destructive">{error}</p>
    ) : (
      <Skeleton className="mt-5 h-40 w-full" />
    );
  }

  return (
    <div className="mt-5 flex flex-col gap-5">
      {error && <p className="text-sm text-destructive">{error}</p>}
      {apps.map((app) => (
        <PartnerKeysSection
          key={app.id}
          app={app}
          allKeys={keys}
          version={version}
          onCreate={onCreate}
          onEditOrigins={onEditOrigins}
          onRevoke={revoke}
        />
      ))}
      <CreatePartnerKeyDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        apps={apps}
        defaultClientAppId={createFor}
        onMint={mint}
      />
      <EditPartnerKeyOriginsDialog
        open={editOpen}
        onOpenChange={setEditOpen}
        partnerKey={editing}
        onSave={setReturnOrigins}
      />
    </div>
  );
}

export function PartnerKeysSections({ apps }: { apps: ClientApp[] }) {
  const { can, ready } = useCan();
  if (!ready || !can('partner_keys.manage') || apps.length === 0) return null;
  return <PartnerKeys apps={apps} />;
}
