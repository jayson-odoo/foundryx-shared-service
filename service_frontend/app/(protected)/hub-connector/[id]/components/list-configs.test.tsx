import { describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import type { HubWin, HubCustomer, HubDelivery } from '@/types/hub-connector';

vi.mock('@/hooks/use-datetime', () => ({
  useDatetime: () => ({ formatDmyDateTime: (v: string) => v }),
}));
vi.mock('@/services/hub-connector-service', () => ({ hubConnectorService: {} }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import { deliveryResult, useDeliveriesListConfig } from './use-deliveries-list-config';
import { useCustomersListConfig } from './use-customers-list-config';
import { useWinsListConfig, winResult } from './use-wins-list-config';
import { useScheduledTasksListConfig, RUN_TASK_ACTION } from '../../components/use-scheduled-tasks-list-config';
import { intervalError } from '../../components/change-schedule-dialog';
import { useHubsListConfig } from '../../components/use-hubs-list-config';

const delivery = (over: Partial<HubDelivery>): HubDelivery => ({
  id: 'd', event: 'availability.updated', customerCode: 'C', customerName: 'Customer', eventCode: null, status: 'SUCCESS',
  attempt: 1, lastCode: 200, lastError: null, createdAt: '', lastAttemptAt: null, ...over,
});

describe('deliveries list config', () => {
  it('offers Send again only for a failed delivery', () => {
    const { result } = renderHook(() => useDeliveriesListConfig('h1'));
    const again = result.current.actions.find((a) => a.id === 'send-again');
    expect(again?.isVisible?.([delivery({ status: 'FAILED' })])).toBe(true);
    expect(again?.isVisible?.([delivery({ status: 'SUCCESS' })])).toBe(false);
  });

  it('states the receiver answer in plain words', () => {
    expect(deliveryResult(delivery({ status: 'PENDING', lastError: 'Delivery failed: ConnectError', lastCode: null }))).toBe(
      'Receiver could not be reached',
    );
    expect(deliveryResult(delivery({ status: 'FAILED', lastCode: 500 }))).toBe('Receiver answered 500');
    expect(deliveryResult(delivery({ status: 'SUCCESS', lastCode: 200 }))).toBe('Delivered');
    expect(deliveryResult(delivery({ status: 'PENDING', lastCode: null, lastError: null }))).toBe('-');
  });
});

describe('customers list config', () => {
  it('has the agreed columns and opens the policy dialog on row click', () => {
    const onEdit = vi.fn();
    const { result } = renderHook(() =>
      useCustomersListConfig({ hubId: 'h1', onCreate: vi.fn(), onEdit, onPreview: vi.fn(), refreshKey: 0 }),
    );
    const ids = result.current.columns.map((c) => c.id);
    expect(ids).toEqual(['customerName', 'customerCode', 'locations', 'brands', 'active', 'updatedAt', 'actions']);
    const row = { id: 'hc' } as HubCustomer;
    result.current.onRowSelect?.(row, 0, [row]);
    expect(onEdit).toHaveBeenCalledWith(row);
    expect(result.current.actions.map((a) => a.id)).toEqual(['edit', 'preview', 'remove']);
  });
});

describe('list filters', () => {
  it('offers the agreed filter fields on each list', () => {
    const hubs = renderHook(() => useHubsListConfig(vi.fn())).result.current;
    expect(hubs.filterFields.map((f) => f.field)).toEqual(['status', 'showPrice']);
    const customers = renderHook(() =>
      useCustomersListConfig({ hubId: 'h1', onCreate: vi.fn(), onEdit: vi.fn(), onPreview: vi.fn(), refreshKey: 0 }),
    ).result.current;
    expect(customers.filterFields.map((f) => f.field)).toEqual(['status']);
    const deliveries = renderHook(() => useDeliveriesListConfig('h1')).result.current;
    expect(deliveries.filterFields[0].options?.map((o) => o.label)).toEqual(['Waiting', 'Delivered', 'Failed']);
  });
});

describe('scheduled tasks list config', () => {
  it('has the agreed columns, Run now and Change schedule (CRM sync row only)', () => {
    const open = vi.fn();
    const { result } = renderHook(() => useScheduledTasksListConfig(open));
    expect(result.current.columns.map((c) => c.id)).toEqual(['name', 'schedule', 'lastRunAt', 'lastError', 'actions']);
    expect(result.current.actions.map((a) => a.id)).toEqual(['run-now', 'change-schedule']);
    expect(RUN_TASK_ACTION.permission).toBe('hub_connector.manage');
    const change = result.current.actions[1];
    expect(change.permission).toBe('hub_connector.manage');
    const row = (key: string) => ({ key, name: key, schedule: '', lastRunAt: null, lastError: null });
    expect(change.isVisible?.([row('crm-sync')])).toBe(true);
    expect(change.isVisible?.([row('delivery-retries')])).toBe(false);
  });

  it('checks the typed interval: empty, 0, 1441 and decimals refused; 1 and 1440 accepted', () => {
    for (const bad of ['', '0', '1441', '2.5', 'abc']) expect(intervalError(bad)).toMatch(/1 to 1440/);
    for (const ok of ['1', '10', '1440']) expect(intervalError(ok)).toBeNull();
  });
});

describe('winners list config', () => {
  const win = (over: Partial<HubWin>): HubWin => ({
    id: 'w', eventCode: 'EV-1', orderRef: 'SO-1', productCode: 'P-1', qty: '1.0000', price: '100.00',
    status: 'won', sendStatus: 'HELD', attempt: 0, lastError: null, lastAttemptAt: null, sentAt: null,
    createdAt: '', ...over,
  });

  it('never has a name or phone column, filters result and send state', () => {
    const { result } = renderHook(() => useWinsListConfig('h1', true));
    const ids = result.current.columns.map((c) => c.id);
    expect(ids).toEqual(['select', 'orderRef', 'eventCode', 'productCode', 'price', 'status', 'sendStatus', 'result', 'createdAt', 'actions']);
    expect(result.current.filterFields.map((f) => f.field)).toEqual(['status', 'sendStatus']);
  });

  it('Send now: anything not yet sent, greyed while Send winners is off', () => {
    const on = renderHook(() => useWinsListConfig('h1', true)).result.current.actions[0];
    expect(on.surfaces).toEqual({ row: true, bulk: true });
    expect(on.permission).toBe('hub_connector.manage');
    expect(on.isVisible?.([win({ sendStatus: 'HELD' }), win({ sendStatus: 'FAILED' })])).toBe(true);
    expect(on.isVisible?.([win({ sendStatus: 'PENDING' })])).toBe(true);
    expect(on.isVisible?.([win({ sendStatus: 'SENT' })])).toBe(false);
    expect(on.isDisabled?.([win({})])).toBe(false);
    const off = renderHook(() => useWinsListConfig('h1', false)).result.current.actions[0];
    expect(off.isDisabled?.([win({})])).toBe(true);
    expect(off.fxDisabledReason?.([win({})])).toBe('Send winners is off for this hub');
  });

  it('says what happened to the send in plain words', () => {
    expect(winResult(win({ sendStatus: 'SENT' }))).toBe('Sent to the CRM');
    expect(winResult(win({ sendStatus: 'HELD' }))).toBe('Held: Send winners is off');
    expect(winResult(win({ sendStatus: 'FAILED', lastError: 'The CRM skipped it.' }))).toBe('The CRM skipped it.');
  });
});
