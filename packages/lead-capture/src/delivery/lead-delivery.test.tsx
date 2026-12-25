/**
 * Crew pass 041306ae: removing the last receiver (right-click menu, after its
 * countdown) left the page on Push with an empty list until a reload. Real
 * receivers hook + a fake adapter, so each reload follows the real timing.
 */
import { act, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { LeadReceiverItem } from '../types/lead-capture';
import { fakeAdapter, fakeReceivers } from '../testing';
import { LeadDelivery } from './lead-delivery';

const receiver: LeadReceiverItem = {
  id: 'r1',
  url: 'https://hooks1.example.com/lead-capture',
  events: ['lead.created'],
  createdAt: '2026-11-17T00:00:00Z',
  lastSuccessAt: null,
};

const listReceivers = vi.fn();
const adapter = fakeAdapter({ receivers: fakeReceivers({ list: () => listReceivers() }) });
let onChanged: () => void = () => {};

vi.mock('@/components/platform/resource-list', () => ({ ResourceList: () => <div>receiver list</div> }));
vi.mock('./use-receiver-list', () => ({
  // The list's onDeferredCommitted / row-menu reload calls this.
  useReceiverList: (_create: () => void, changed: () => void) => {
    onChanged = changed;
    return {};
  },
}));
vi.mock('./add-receiver-dialog', () => ({ AddReceiverDialog: () => null }));
vi.mock('./pull-only-panel', () => ({ PullOnlyPanel: () => <div>leads address</div> }));

describe('Delivery page', () => {
  it('switches to Pull only once the last receiver is removed (no reload)', async () => {
    listReceivers.mockResolvedValue([receiver]);
    render(<LeadDelivery adapter={adapter} access={{ view: true, manage: true }} />);
    await screen.findByText('receiver list');

    // A committed Remove of the last receiver: the receivers reload, empty.
    listReceivers.mockResolvedValue([]);
    await act(async () => {
      onChanged();
    });
    await waitFor(() => expect(screen.getByText('leads address')).toBeInTheDocument());
    expect(screen.queryByText('receiver list')).not.toBeInTheDocument();
  });
});
