import { describe, expect, it } from 'vitest';
import type { AutocountEtlTask, AutocountRepush } from '@/types/autocount';
import {
  AC_FIELD_REF_PRESET,
  entityLabelMany,
  presetOptionsForField,
  sendStatusLine,
} from './autocount-meta';

// S5 review BLOCKER 2 (FE half) - foolproof-UI: the Transform picker must
// offer ONLY combinations the server accepts (`mapping.FIELD_REF_TRANSFORMS`,
// `company_service.replace_mapping`), never a ref preset an operator could
// pick and then have the save silently 422 on.

describe('presetOptionsForField', () => {
  it('offers ONLY its own matching ref preset for a *_ref field', () => {
    expect(presetOptionsForField('customer_ref')).toEqual([
      { value: 'ref_customer', label: 'Customer ref' },
    ]);
    expect(presetOptionsForField('supplier_ref')).toEqual([
      { value: 'ref_supplier', label: 'Supplier ref' },
    ]);
    expect(presetOptionsForField('sales_agent_ref')).toEqual([
      { value: 'ref_sales_agent', label: 'Sales agent ref' },
    ]);
  });

  it('never offers ANY ref preset for a non-ref field', () => {
    const options = presetOptionsForField('status');
    expect(options.some((o) => o.value.startsWith('ref_'))).toBe(false);
    // The ordinary presets are all still there.
    expect(options.map((o) => o.value)).toEqual(
      expect.arrayContaining(['text', 'boolean', 'decimal', 'integer', 'date', 'custom']),
    );
  });

  it('never offers a ref preset when no field is chosen yet', () => {
    const options = presetOptionsForField('');
    expect(options.some((o) => o.value.startsWith('ref_'))).toBe(false);
  });

  it('product_ref/warehouse_ref are absent from the field->ref-preset map (line fields are code-generated, never operator-mapped)', () => {
    expect(AC_FIELD_REF_PRESET.product_ref).toBeUndefined();
    expect(AC_FIELD_REF_PRESET.warehouse_ref).toBeUndefined();
  });
});

// Plan sprint-5/01 (AC-01-16/17) - the DB company's entity catalogue + kind labels.
// Plan sprint-5/08 (AC-08-10/18) - the open (http) company kind + entity set.
import {
  AC_DOC_FEED_KEYS,
  AC_HTTP_ENTITY_TYPES,
  AC_HTTP_ONLY_ENTITY_TYPES,
  AC_NEW_MASTER_ENTITY_TYPES,
  AC_SQL_DB_ENTITY_TYPES,
  entitiesForSourceKind,
  isHttpOnlyEntity,
  sourceKindLabel,
} from './autocount-meta';

describe('AC_SQL_DB_ENTITY_TYPES (AC-01-17)', () => {
  it('is exactly the twenty sql_db entities - customer + supplier + brand + linked docs + billing included, GRN absent', () => {
    // sprint-5/08 S4 (AC-08-31) added `brand` - was ten before that commit
    // (this literal went stale until sprint-5/08 review round 1).
    expect(AC_SQL_DB_ENTITY_TYPES).toEqual([
      'customer',
      'supplier',
      'product_category',
      'unit_of_measure',
      'warehouse',
      'product',
      'sales_agent',
      'sales_order',
      'purchase_order',
      'shipping_order',
      'brand',
      // AC-CANCEL-PULL - Cancel SO/PO + Consignment/Return.
      'cancel_sales_order',
      'cancel_purchase_order',
      'consignment',
      'consignment_return',
      // Plan 32 - billing documents + the AR snapshot.
      'invoice',
      'cash_sale',
      'credit_note',
      'debit_note',
      'ar_outstanding',
      // SS-AR-KNOCKOFFS - the knock-off record.
      'ar_knockoffs',
      // AR-DOCS-FEED-SS - the receivable documents record.
      'ar_documents',
      'receivable_accounts',
      // SS-GL-JOURNALS - the GL journal month record.
      'gl_journal_lines',
      // GL-ACCOUNTS-SS - the chart of accounts record.
      'gl_accounts',
      // AUTOCOUNT-USERS-SS - AutoCount's own user list.
      'external_user',
    ]);
    expect(AC_SQL_DB_ENTITY_TYPES).not.toContain('goods_received_note');
  });

  it('is a strict superset of the API company\'s seven (regression pin)', () => {
    for (const t of AC_NEW_MASTER_ENTITY_TYPES) expect(AC_SQL_DB_ENTITY_TYPES).toContain(t);
    expect(AC_NEW_MASTER_ENTITY_TYPES).toHaveLength(7);
  });

  it('entitiesForSourceKind picks the list by company kind', () => {
    // fix/autocount-add-http-only-entity-on-db-company - a `db` company's
    // list is the sql_db set PLUS the HTTP-only entities (stock_balance) -
    // this already works server-side (`_update_http_task` runs before the
    // "DB company reads only its own connection" rule), so foolproof-UI now
    // offers it. `api`/`http` are untouched.
    // sprint-5/14 section 11 (AC-14-47): `branch` is HTTP-only too, so a db
    // company's list is the sql_db set PLUS every HTTP-only entity.
    expect(entitiesForSourceKind('db')).toEqual([...AC_SQL_DB_ENTITY_TYPES, ...AC_HTTP_ONLY_ENTITY_TYPES]);
    expect(entitiesForSourceKind('db')).toEqual(expect.arrayContaining(['stock_balance', 'branch']));
    expect(entitiesForSourceKind('api')).toBe(AC_NEW_MASTER_ENTITY_TYPES);
    expect(entitiesForSourceKind('http')).toBe(AC_HTTP_ENTITY_TYPES);
  });
});

describe('AC_HTTP_ONLY_ENTITY_TYPES (fix/autocount-add-http-only-entity-on-db-company)', () => {
  it('is exactly the HTTP entities with no sql_db variant - stock_balance, branch (AC-14-47) and item_class (plan 37)', () => {
    expect([...AC_HTTP_ONLY_ENTITY_TYPES].sort()).toEqual(['branch', 'item_class', 'payment_term', 'stock_balance']);
  });

  it('every other HTTP entity is also SQL-extractable', () => {
    for (const t of AC_HTTP_ENTITY_TYPES) {
      if (t === 'stock_balance' || t === 'branch' || t === 'item_class' || t === 'payment_term') continue;
      expect(AC_SQL_DB_ENTITY_TYPES).toContain(t);
    }
  });

  it('isHttpOnlyEntity', () => {
    expect(isHttpOnlyEntity('stock_balance')).toBe(true);
    expect(isHttpOnlyEntity('branch')).toBe(true);
    expect(isHttpOnlyEntity('item_class')).toBe(true);
    expect(isHttpOnlyEntity('payment_term')).toBe(true);
    expect(isHttpOnlyEntity('product')).toBe(false);
    expect(isHttpOnlyEntity('goods_received_note')).toBe(false);
  });
});

describe('AC_HTTP_ENTITY_TYPES (AC-08-18)', () => {
  it('is exactly the six confirmed open-API masters plus stock_balance (sprint-5/10, AC-10-40) plus branch (sprint-5/14, AC-14-47)', () => {
    expect([...AC_HTTP_ENTITY_TYPES].sort()).toEqual(
      [
        'product',
        'customer',
        'warehouse',
        'product_category',
        'brand',
        'unit_of_measure',
        'stock_balance',
        'branch',
        'item_class',
        'payment_term',
      ].sort(),
    );
  });

  it('branch is an HTTP entity but never a sql_db one (AC-14-47)', () => {
    expect(AC_HTTP_ENTITY_TYPES).toContain('branch');
    expect(AC_SQL_DB_ENTITY_TYPES).not.toContain('branch');
    expect(AC_HTTP_ONLY_ENTITY_TYPES).toContain('branch');
    expect(entitiesForSourceKind('http')).toContain('branch');
    expect(entitiesForSourceKind('api')).not.toContain('branch');
  });
});

describe('sourceKindLabel (AC-01-16, AC-08-10)', () => {
  it('labels the three kinds and humanizes anything else', () => {
    expect(sourceKindLabel('api')).toBe('API (basic auth)');
    expect(sourceKindLabel('http')).toBe('API (no auth)');
    expect(sourceKindLabel('db')).toBe('Database');
    expect(sourceKindLabel('something_else')).toBe('Something else');
  });
});

describe('AC_DOC_FEED_KEYS (AC-14-46/47, plan 14 section 11)', () => {
  it('has the three document feeds - branches left the doc feed, plan 72 added project registrations', () => {
    expect(AC_DOC_FEED_KEYS).toEqual(['delivery_orders', 'goods_receive_notes', 'project_registrations']);
    expect(AC_DOC_FEED_KEYS).toHaveLength(3);
    expect(AC_DOC_FEED_KEYS).not.toContain('branches');
  });
});

describe('sendStatusLine (SS-REPUSH-ALL)', () => {
  const at = (iso: string) => `AT<${iso}>`;
  const repush = (state: AutocountRepush['state']): AutocountRepush => ({
    state, startedAt: '2026-12-23T01:00:00Z', finishedAt: null, refused: 0,
  });
  const task = (over: Partial<AutocountEtlTask> = {}) => ({
    entityType: 'sales_order', etlStatus: 'active' as const, lastRunAt: '2026-12-23T02:00:00Z',
    waitingToSend: 9000, repush: null, sendResumesAt: null, ...over,
  });

  it.each([
    ['reading', task({ repush: repush('reading') }), 'Re-push: reading sales orders, 9,000 waiting to be sent'],
    ['reading, none yet', task({ repush: repush('reading'), waitingToSend: 0 }), 'Re-push: reading sales orders'],
    ['sending', task({ repush: repush('sending'), waitingToSend: 165000 }), 'Re-push: 165,000 waiting to be sent'],
    ['the last one is sent, its time not written', task({ repush: repush('sending'), waitingToSend: 0 }), 'Re-push: finishing'],
    ['paused', task({ repush: repush('sending'), etlStatus: 'paused' }), 'Paused, 9,000 waiting to be sent'],
    ['paused before reading', task({ repush: repush('reading'), etlStatus: 'paused', waitingToSend: 0 }), 'Re-push: paused'],
    ['off hours', task({ repush: repush('sending'), sendResumesAt: '2026-12-23T23:00:00Z' }), '9,000 waiting, goes on at AT<2026-12-23T23:00:00Z>'],
    ['no re-push', task(), '9,000 waiting to be sent'],
    ['a change after a finished re-push', task({ repush: repush('done'), waitingToSend: 1 }), '1 waiting to be sent'],
    ['done', task({ repush: repush('done'), waitingToSend: 0 }), null],
    ['nothing waits', task({ waitingToSend: 0 }), null],
    ['never ran', task({ lastRunAt: null }), null],
  ])('%s', (_name, input, expected) => {
    const line = sendStatusLine(input, at);
    expect(line).toBe(expected);
    expect(line ?? '').not.toMatch(/finished|all sent/i);
  });

  it('names more than one of the entity', () => {
    expect(['customer', 'product_category', 'delivery_branch', 'ar_knockoffs'].map(entityLabelMany)).toEqual([
      'customers', 'product categories', 'delivery branches', 'AR knock-offs',
    ]);
  });
});
