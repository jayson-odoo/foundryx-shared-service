'use client';

import { Container } from '@/components/common/container';
import { RequirePermission } from '@/components/common/require-permission';
import { PageHeader } from '@/components/platform/page-header';
import { Planner3dSettingsForm } from './components/planner3d-settings-form';

/** 3D Planner > Settings (SS-PLANNER3D-CLAUDE-WORKER): model engine, Anthropic connection, spend caps. */
export default function Planner3dSettingsPage() {
  return (
    <RequirePermission permission="planner3d.settings.manage">
      <Container width="fluid">
        <PageHeader />
        <Planner3dSettingsForm />
      </Container>
    </RequirePermission>
  );
}
