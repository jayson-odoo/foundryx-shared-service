'use client';

import { useCallback, useState } from 'react';
import { Container } from '@/components/common/container';
import { useHideMainAction } from '@/components/fx/actions/page-actions-context';
import { ResourceList } from '@/components/platform/resource-list';
import { useAutocountCompanies } from '@/hooks/use-autocount-pull';
import { useCan } from '@/hooks/use-can';
import { AC_COMPANIES_READ, AC_PULL_MANAGE, AC_SYNC_READ } from '../../components/autocount-meta';
import { BuildSnapshotDialog } from './build-snapshot-dialog';
import { IssueKeyDialog } from './issue-key-dialog';
import { useAutocountPullListConfig } from './use-pull-list-config';

/**
 * `/autocount/pull` (AC-10-38) - Keys | Snapshots on the Resource shell.
 * Issue key and Build snapshot are dialogs (never a hand-rolled page), fired
 * from the segment-aware Create button.
 */
export function PullView() {
  const { can, ready } = useCan();
  // Permission hint standard: never ask for companies the user may not view.
  const canReadCompanies = can(AC_COMPANIES_READ);
  const { companies } = useAutocountCompanies(ready && canReadCompanies);
  const [issueOpen, setIssueOpen] = useState(false);
  const [buildOpen, setBuildOpen] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const reload = useCallback(() => setReloadKey((k) => k + 1), []);
  // Foundryx UIUX: the page has one red action; a dialog's own button takes over.
  useHideMainAction(issueOpen || buildOpen);

  const config = useAutocountPullListConfig({
    companies,
    onIssueKey: () => setIssueOpen(true),
    onBuildSnapshot: () => setBuildOpen(true),
    canIssueKey: can(AC_SYNC_READ),
    canReadCompanies,
    canManagePull: can(AC_PULL_MANAGE),
  });

  return (
    <Container width="fluid">
      <ResourceList key={reloadKey} config={config} />
      <IssueKeyDialog
        open={issueOpen}
        onOpenChange={setIssueOpen}
        companies={companies}
        onIssued={reload}
      />
      <BuildSnapshotDialog
        open={buildOpen}
        onOpenChange={setBuildOpen}
        companies={companies}
        onBuilt={reload}
      />
    </Container>
  );
}
