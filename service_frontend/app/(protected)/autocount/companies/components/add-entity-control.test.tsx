import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { AutocountEntityConfig } from '@/types/autocount';
import { AddEntityControl } from './add-entity-control';

function entity(over: Partial<AutocountEntityConfig> = {}): AutocountEntityConfig {
  return {
    id: 'e1',
    entityType: 'product_category',
    syncMode: 'SCHEDULED_REVIEW',
    sourceImpl: 'sql_db',
    recordCap: 200,
    initialLookbackDays: 30,
    enabled: true,
    lastSuccessAt: null,
    lastAttemptAt: null,
    watermarkAt: null,
    consecutiveFailures: 0,
    lastError: null,
    etlStatus: 'draft',
    ...over,
  };
}

const SEVEN = [
  'product_category', 'unit_of_measure', 'warehouse', 'product', 'sales_agent',
  'sales_order', 'purchase_order',
];

describe('AddEntityControl (plan 22 S4, AC-22-23)', () => {
  it('offers only the masters fan-out entities NOT already configured', async () => {
    render(
      <AddEntityControl
        entities={[entity({ entityType: 'product_category' })]}
        sourceKind="api"
        onAdd={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    expect(await screen.findByRole('option', { name: 'Unit of measure' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Warehouse' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Product' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Sales agent' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Product category' })).not.toBeInTheDocument();
  });

  it('withholds Configure until an entity is picked, then calls onAdd with it', async () => {
    const onAdd = vi.fn();
    render(<AddEntityControl entities={[]} sourceKind="api" onAdd={onAdd} />);
    expect(screen.getByTestId('add-entity-configure')).toBeDisabled();
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    fireEvent.click(await screen.findByRole('option', { name: 'Product' }));
    const button = screen.getByTestId('add-entity-configure');
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(onAdd).toHaveBeenCalledWith('product');
  });

  it('offers the two document entities (plan 22 S5) alongside the masters', () => {
    render(<AddEntityControl entities={[]} sourceKind="api" onAdd={vi.fn()} />);
    expect(screen.getByRole('combobox')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('combobox'));
    expect(screen.getByText('Sales order')).toBeInTheDocument();
    expect(screen.getByText('Purchase order')).toBeInTheDocument();
  });

  it('renders nothing once every DB-source entity is already configured', () => {
    const all = SEVEN.map((entityType) => entity({ id: entityType, entityType }));
    const { container } = render(
      <AddEntityControl entities={all} sourceKind="api" onAdd={vi.fn()} />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});

describe('AddEntityControl - company kind (plan sprint-5/01, AC-01-17)', () => {
  it('an API company keeps today\'s seven - customer/supplier are API-seeded, never added', () => {
    render(<AddEntityControl entities={[]} sourceKind="api" onAdd={vi.fn()} />);
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    expect(screen.getAllByRole('option')).toHaveLength(7);
    expect(screen.queryByRole('option', { name: 'Customer' })).not.toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Supplier' })).not.toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Goods received note' })).not.toBeInTheDocument();
  });

  it('a DB company offers all fifteen sql_db entities incl. customer + supplier + brand + linked docs, never GRN', () => {
    // sprint-5/08 S4 (AC-08-31) added `brand` to the DB-capable entity set
    // (a DB task can feed it too) - was ten before that commit.
    render(<AddEntityControl entities={[]} sourceKind="db" onAdd={vi.fn()} />);
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    const names = screen.getAllByRole('option').map((o) => o.textContent);
    expect(names).toEqual(
      expect.arrayContaining([
        'Customer', 'Supplier', 'Product category', 'Unit of measure', 'Warehouse',
        'Product', 'Sales agent', 'Sales order', 'Purchase order', 'Shipping order', 'Brand',
        // AC-CANCEL-PULL
        'Cancel sales order', 'Cancel purchase order', 'Consignment', 'Consignment return',
        // Plan 32
        'Invoice', 'Cash sale', 'Credit note', 'Debit note', 'AR outstanding',
        // SS-AR-KNOCKOFFS
        'AR knock-offs', 'AR documents',
        // SS-GL-JOURNALS
        'GL journal lines',
        // GL-ACCOUNTS-SS
        'GL accounts',
        'AutoCount user',
      ]),
    );
    expect(names).not.toContain('Goods received note');
  });

  // fix/autocount-add-http-only-entity-on-db-company - Stock balance has no
  // `sql_db` variant (D4), but the backend already accepts an
  // `autocount_http` task on ANY company kind (AC-08-13) - a DB company's
  // picker now offers it too (foolproof-UI: offer what already works),
  // alongside the eleven sql_db entities (twelve total).
  it('a DB company also offers Stock balance (HTTP-only, no sql_db variant)', () => {
    render(<AddEntityControl entities={[]} sourceKind="db" onAdd={vi.fn()} />);
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    const names = screen.getAllByRole('option').map((o) => o.textContent);
    // sprint-5/14 section 11 (AC-14-47): Branch is HTTP-only as well, so a DB
    // company is offered it beside Stock balance (thirteen total).
    // AC-CANCEL-PULL: + the four linked documents (seventeen).
    // Plan 32: + the four billing documents and AR outstanding (twenty-two).
    // Plan 37: + Item class, HTTP-only (twenty-three).
    // Plan 60: + Payment term, HTTP-only (twenty-four).
    // SS-AR-KNOCKOFFS: + AR knock-offs (twenty-five).
    // SS-GL-JOURNALS: + GL journal lines (twenty-six).
    // GL-ACCOUNTS-SS: + GL accounts (twenty-seven).
    // AR-DOCS-FEED-SS: + AR documents (twenty-eight).
    // AUTOCOUNT-USERS-SS: + AutoCount user (twenty-nine).
    expect(names).toHaveLength(29);
    expect(names).toContain('Payment term');
    expect(names).toContain('Stock balance');
    expect(names).toContain('Branch');
    expect(names).toContain('Item class');
  });

  it('a DB company\'s list drops the entities already configured', () => {
    render(
      <AddEntityControl
        entities={[entity({ entityType: 'customer' }), entity({ id: 'e2', entityType: 'sales_order' })]}
        sourceKind="db"
        onAdd={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    const names = screen.getAllByRole('option').map((o) => o.textContent);
    // 29 offered minus the two configured.
    expect(names).toHaveLength(27);
    expect(names).not.toContain('Customer');
    expect(names).not.toContain('Sales order');
    expect(names).toContain('Supplier');
    expect(names).toContain('Brand');
    expect(names).toContain('Stock balance');
  });

  it('after Stock balance is configured on a DB company, it drops out of the picker', () => {
    render(
      <AddEntityControl
        entities={[entity({ entityType: 'stock_balance', sourceImpl: 'autocount_http' })]}
        sourceKind="db"
        onAdd={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    const names = screen.getAllByRole('option').map((o) => o.textContent);
    // 29 offered minus Stock balance.
    expect(names).toHaveLength(28);
    expect(names).not.toContain('Stock balance');
  });
});

describe('AddEntityControl - open (http) company kind (sprint-5/08, AC-08-18)', () => {
  it('an open company offers the six confirmed open-API masters plus stock_balance (sprint-5/10, AC-10-40)', () => {
    render(<AddEntityControl entities={[]} sourceKind="http" onAdd={vi.fn()} />);
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    const names = screen.getAllByRole('option').map((o) => o.textContent);
    expect(names).toEqual(
      expect.arrayContaining([
        'Product', 'Customer', 'Warehouse', 'Product category', 'Brand', 'Unit of measure',
        'Stock balance', 'Branch', 'Item class', 'Payment term',
      ]),
    );
    expect(names).toHaveLength(10);
  });

  it("an open company's list drops entities already configured", () => {
    render(
      <AddEntityControl
        entities={[entity({ entityType: 'product' })]}
        sourceKind="http"
        onAdd={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    const names = screen.getAllByRole('option').map((o) => o.textContent);
    expect(names).toHaveLength(9);
    expect(names).not.toContain('Product');
  });

  it('picking Stock balance calls onAdd with the entity type (foolproof-UI: real click, not a URL)', async () => {
    const onAdd = vi.fn();
    render(<AddEntityControl entities={[]} sourceKind="http" onAdd={onAdd} />);
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    fireEvent.click(await screen.findByRole('option', { name: 'Stock balance' }));
    fireEvent.click(screen.getByTestId('add-entity-configure'));
    expect(onAdd).toHaveBeenCalledWith('stock_balance');
  });
});

describe('AddEntityControl - Branch on an http company (sprint-5/14 section 11, AC-14-47)', () => {
  it('offers Branch, and picking it calls onAdd with the entity type', async () => {
    const onAdd = vi.fn();
    render(<AddEntityControl entities={[]} sourceKind="http" onAdd={onAdd} />);
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    expect(await screen.findByRole('option', { name: 'Branch' })).toBeInTheDocument();
    // Brand stays a distinct option (control: the new label is not a rename).
    expect(screen.getByRole('option', { name: 'Brand' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('option', { name: 'Branch' }));
    fireEvent.click(screen.getByTestId('add-entity-configure'));
    expect(onAdd).toHaveBeenCalledWith('branch');
  });

  it('an api company never offers Branch', () => {
    render(<AddEntityControl entities={[]} sourceKind="api" onAdd={vi.fn()} />);
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    expect(screen.queryByRole('option', { name: 'Branch' })).not.toBeInTheDocument();
  });

  it('once Branch is configured it drops out of the picker', () => {
    render(
      <AddEntityControl
        entities={[entity({ entityType: 'branch', sourceImpl: 'autocount_http' })]}
        sourceKind="http"
        onAdd={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole('combobox', { name: 'Add entity' }));
    expect(screen.queryByRole('option', { name: 'Branch' })).not.toBeInTheDocument();
  });
});
