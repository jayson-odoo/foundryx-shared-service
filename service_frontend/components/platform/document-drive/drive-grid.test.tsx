import { DndContext } from '@dnd-kit/core';
import { render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import type { FolderListing } from '@/types/documents';
import { DriveGrid } from './drive-grid';

vi.mock('@/hooks/use-datetime', () => ({ useDatetime: () => ({ formatDate: () => '25/12/2026' }) }));

it('on a phone the list gives the name the whole row beside the tick box (F61)', () => {
  const listing = {
    folders: [],
    files: [{ id: 'f1', name: 'zzt-quotation.pdf', versionCount: 1, updatedAt: '', currentVersion: { sizeBytes: 10 } }],
    breadcrumb: [],
  } as unknown as FolderListing;
  const noop = () => undefined;
  render(
    <DndContext>
      <DriveGrid
        listing={listing}
        view="list"
        isFolderSelected={() => false}
        isFileSelected={() => false}
        onToggleFolder={noop}
        onToggleFile={noop}
        onOpenFolder={noop}
        onPreviewFile={noop}
        onContextMenu={noop}
        onClearSelection={noop}
      />
    </DndContext>,
  );
  const row = screen.getByText('zzt-quotation.pdf').closest('[data-entry="file"]');
  // The fixed Type / Size / Modified columns start where those cells do: from `sm` up.
  expect(row).toHaveClass('grid-cols-[auto_minmax(0,1fr)]', 'sm:grid-cols-[auto_1fr_8rem_6rem_9rem]');
});
