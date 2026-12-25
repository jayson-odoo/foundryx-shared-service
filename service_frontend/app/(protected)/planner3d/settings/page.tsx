'use client';

import { useState } from 'react';
import { Settings } from 'lucide-react';
import { Container } from '@/components/common/container';
import { RequirePermission } from '@/components/common/require-permission';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { PageHeader } from '@/components/platform/page-header';
import { ScheduledTasksDialog } from '@/components/platform/scheduled-tasks';
import { PLANNER3D_TASK_SOURCE } from '@/hooks/use-planner3d';
import { Planner3dSettingsForm } from './components/planner3d-settings-form';
import { SettingsHistoryDialog } from './components/settings-history-dialog';

/** 3D Planner > Settings (SS-PLANNER3D-CLAUDE-WORKER): model engine, Anthropic connection, spend caps. */
export default function Planner3dSettingsPage() {
  const [tasksOpen, setTasksOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  return (
    <RequirePermission permission="planner3d.settings.manage">
      <Container width="fluid">
        <PageHeader
          actions={
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="outline" mode="icon" aria-label="Settings">
                  <Settings className="size-4" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem onSelect={() => setTasksOpen(true)}>Scheduled tasks</DropdownMenuItem>
                <DropdownMenuItem onSelect={() => setHistoryOpen(true)}>History</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          }
        />
        <Planner3dSettingsForm />
      </Container>
      <ScheduledTasksDialog open={tasksOpen} onOpenChange={setTasksOpen} source={PLANNER3D_TASK_SOURCE} />
      <SettingsHistoryDialog open={historyOpen} onOpenChange={setHistoryOpen} />
    </RequirePermission>
  );
}
