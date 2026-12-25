'use client';

import { useCallback, useState } from 'react';
import { ResourceList } from '@/components/platform/resource-list';
import { LeadCaptureRoot, useLeadCapture } from '../context';
import { useLeadFields, useLeadSources } from '../hooks/use-lead-capture';
import type { FormMapRow } from '../lib/lead-field-map';
import { AddFormDialog } from './add-form-dialog';
import { LeadFieldsCard } from './lead-fields-card';
import { MapFieldsDialog, type MapTarget } from './map-fields-dialog';
import { useFormMapList } from './use-form-map-list';
import type { LeadFieldsProps } from '../types';

/**
 * Lead Capture > Fields (lane L-D, AC-64-57): the product's own lead fields and
 * each form's field map (any form question to any of those fields).
 */
export function LeadFields({ hideFieldList, initialSourceId, ...props }: LeadFieldsProps) {
  return (
    <LeadCaptureRoot {...props} title={(words) => words.fieldsTitle}>
      <Fields hideFieldList={hideFieldList} initialSourceId={initialSourceId} />
    </LeadCaptureRoot>
  );
}

function Fields({ hideFieldList, initialSourceId }: Pick<LeadFieldsProps, 'hideFieldList' | 'initialSourceId'>) {
  const { access, words } = useLeadCapture();
  const canManage = access.manage;
  const fields = useLeadFields();
  const sources = useLeadSources();
  const [target, setTarget] = useState<MapTarget | null>(null);
  const [adding, setAdding] = useState(false);
  const [nonce, setNonce] = useState(0);

  const onOpen = useCallback(
    (row: FormMapRow) => setTarget({ sourceId: row.sourceId, formId: row.formId, formName: row.formName }),
    [],
  );
  const onCreate = useCallback(() => setAdding(true), []);
  const config = useFormMapList(onOpen, onCreate, initialSourceId);

  const refreshMaps = () => {
    sources.reload();
    setNonce((n) => n + 1);
  };

  return (
    <>
        <div className="flex flex-col gap-5">
          {hideFieldList ? null : (
          <LeadFieldsCard
            state={fields}
            saving={fields.saving}
            save={fields.save}
            canManage={canManage}
            onSaved={() => {
              fields.reload();
              refreshMaps();
            }}
          />
          )}
          <div className="flex flex-col gap-2">
            <h2 className="text-base font-semibold text-foreground">{words.formMaps}</h2>
            <ResourceList key={nonce} config={config} hideHeader restoreFromCtx />
          </div>
        </div>

      <AddFormDialog open={adding} sources={sources.data ?? []} onOpenChange={setAdding} onPick={setTarget} />
      <MapFieldsDialog
        target={target}
        sources={sources.data ?? []}
        fields={fields.data?.data ?? []}
        canManage={canManage}
        onClose={() => setTarget(null)}
        onSaved={refreshMaps}
      />
    </>
  );
}
