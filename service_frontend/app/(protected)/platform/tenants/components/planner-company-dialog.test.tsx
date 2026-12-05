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
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith({ code: 'acme', displayName: null, active: false }),
    );
  });

  it('shows the refusal message when the save is refused', async () => {
    const onSave = vi.fn().mockRejectedValue(new Error('Use 1 to 32 letters, digits, - or _.'));
    render(<PlannerCompanyDialog onClose={vi.fn()} onSave={onSave} />);
    fireEvent.change(screen.getByLabelText(/Code/), { target: { value: 'bad code' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Use 1 to 32 letters, digits, - or _.');
  });
});
