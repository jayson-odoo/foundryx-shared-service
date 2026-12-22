'use client';

import { useCallback, useState } from 'react';
import { ResourceList } from '@/components/platform/resource-list';
import { toast } from '@/lib/toast';
import type { Planner3dCompany } from '@/types/planner3d-companies';
import { PlannerCompanyDialog, type PlannerCompanyDialogValues } from './planner-company-dialog';
import { usePlannerCompanies } from './use-planner-companies';
import { usePlannerCompaniesListConfig } from './use-planner-companies-list-config';

export interface PlannerCompaniesTabProps {
  tenantId: string;
}

type DialogState = { mode: 'create' } | { mode: 'edit'; company: Planner3dCompany } | null;

/** Operator surface of a tenant's public-planner company codes (contract 8):
 *  register a code, change its display name, turn it on or off. */
export function PlannerCompaniesTab({ tenantId }: PlannerCompaniesTabProps) {
  const { list, refreshKey, create, update } = usePlannerCompanies(tenantId);
  const [dialog, setDialog] = useState<DialogState>(null);

  const onCreate = useCallback(() => setDialog({ mode: 'create' }), []);
  const onEdit = useCallback((company: Planner3dCompany) => setDialog({ mode: 'edit', company }), []);
  const onSetActive = useCallback(
    async (company: Planner3dCompany, active: boolean) => {
      try {
        await update(company.id, { active });
      } catch (e) {
        toast.error(e instanceof Error ? e.message : 'Could not save.');
      }
    },
    [update],
  );

  const config = usePlannerCompaniesListConfig({ list, refreshKey, onCreate, onEdit, onSetActive });

  const handleSave = async (values: PlannerCompanyDialogValues) => {
    if (dialog?.mode === 'edit') {
      await update(dialog.company.id, { displayName: values.displayName, active: values.active });
    } else {
      await create({ code: values.code, displayName: values.displayName });
    }
    setDialog(null);
  };

  return (
    <>
      <ResourceList config={config} hideHeader />
      {dialog && (
        <PlannerCompanyDialog
          key={dialog.mode === 'edit' ? dialog.company.id : 'new'}
          company={dialog.mode === 'edit' ? dialog.company : undefined}
          onClose={() => setDialog(null)}
          onSave={handleSave}
        />
      )}
    </>
  );
}
