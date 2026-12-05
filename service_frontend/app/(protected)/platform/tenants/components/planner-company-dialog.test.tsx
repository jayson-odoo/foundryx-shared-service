import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PlannerCompanyDialog } from './planner-company-dialog';

const acme = { id: 'c1', tenantId: 't1', code: 'acme', displayName: 'Acme', active: true };

describe('PlannerCompanyDialog', () => {
  it('needs a code before Create is enabled', () => {
    render(<PlannerCompanyDialog onClose={vi.fn()} onSave={vi.fn()} />);
    expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Code/), { target: { value: 'acme' } });
    expect(screen.getByRole('button', { name: 'Create' })).toBeEnabled();
  });

  it('edits display name and active, with the code fixed', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    render(<PlannerCompanyDialog company={acme} onClose={vi.fn()} onSave={onSave} />);
    expect(screen.getByLabelText(/Code/)).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Display name'), { target: { value: '  ' } });
    fireEvent.click(screen.getByRole('switch'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    // Edit sends "" to clear (the backend reads null as "leave as is").
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith({ code: 'acme', displayName: '', active: false }),
    );
  });

  it('create sends null for an empty display name', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    render(<PlannerCompanyDialog onClose={vi.fn()} onSave={onSave} />);
    fireEvent.change(screen.getByLabelText(/Code/), { target: { value: 'acme' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith({ code: 'acme', displayName: null, active: true }),
    );
  });

  it.each(['bad code', 'a.b', 'x'.repeat(33), '   ', 'café'])(
    'keeps Create disabled for a code the backend refuses: %j',
    (code) => {
      render(<PlannerCompanyDialog onClose={vi.fn()} onSave={vi.fn()} />);
      fireEvent.change(screen.getByLabelText(/Code/), { target: { value: code } });
      expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled();
    },
  );

  it.each(['a', 'Acme_01', 'acme-co', 'x'.repeat(32), ' acme '])(
    'enables Create for a code the backend accepts: %j',
    (code) => {
      render(<PlannerCompanyDialog onClose={vi.fn()} onSave={vi.fn()} />);
      fireEvent.change(screen.getByLabelText(/Code/), { target: { value: code } });
      expect(screen.getByRole('button', { name: 'Create' })).toBeEnabled();
    },
  );

  it('shows the refusal message when the save is refused', async () => {
    const onSave = vi.fn().mockRejectedValue(new Error('This code is already registered.'));
    render(<PlannerCompanyDialog onClose={vi.fn()} onSave={onSave} />);
    fireEvent.change(screen.getByLabelText(/Code/), { target: { value: 'taken' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('This code is already registered.');
  });
});
