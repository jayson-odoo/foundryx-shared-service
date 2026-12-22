import { afterEach, describe, expect, it, vi } from 'vitest';

// FOSS-26: form exports come from the server export routes, which run every
// cell through the formula guard and have no list page-size cap. A client
// build from the list endpoint wrote `=1+1` raw and asked for 10,000 rows
// (the list caps at 200, so the export failed with a 422).
const apiFetch = vi.fn();
const apiFetchText = vi.fn();
vi.mock('@/lib/api-client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api-client')>()),
  apiFetch: (...a: unknown[]) => apiFetch(...a),
  apiFetchText: (...a: unknown[]) => apiFetchText(...a),
}));

import { realFormService } from './form-service.real';

const QUERY = {
  page: 3,
  pageSize: 25,
  search: 'ada',
  sort: { id: 'submittedAt', desc: true },
  segment: 'submitted',
};

function sentUrl(): URL {
  expect(apiFetchText).toHaveBeenCalledTimes(1);
  return new URL(String(apiFetchText.mock.calls[0][0]), 'http://x.invalid');
}

describe('form exports use the server export routes', () => {
  afterEach(() => {
    apiFetch.mockReset();
    apiFetchText.mockReset();
  });

  it('submissions export returns the server CSV as is', async () => {
    apiFetchText.mockResolvedValue("answers.note\n'=1+1\n-5\n");
    const csv = await realFormService.exportSubmissions('f1', QUERY, ['answers.note', 'respondent']);
    expect(csv).toBe("answers.note\n'=1+1\n-5\n");
    expect(apiFetch).not.toHaveBeenCalled();
    const url = sentUrl();
    expect(url.pathname).toBe('/forms/f1/submissions/export');
    expect(url.searchParams.get('columns')).toBe('answers.note,respondent');
    expect(url.searchParams.get('search')).toBe('ada');
    expect(url.searchParams.get('sort_by')).toBe('submittedAt');
    expect(url.searchParams.get('sort_dir')).toBe('desc');
    expect(url.searchParams.get('segment')).toBe('submitted');
    expect(url.searchParams.has('page_size')).toBe(false);
    expect(url.searchParams.has('page')).toBe(false);
  });

  it('forms list export returns the server CSV as is', async () => {
    apiFetchText.mockResolvedValue("name\n'@SUM(1)\n");
    const csv = await realFormService.export(
      { page: 0, pageSize: 25, statusView: 'active' },
      ['name', 'status'],
    );
    expect(csv).toBe("name\n'@SUM(1)\n");
    expect(apiFetch).not.toHaveBeenCalled();
    const url = sentUrl();
    expect(url.pathname).toBe('/forms/export');
    expect(url.searchParams.get('columns')).toBe('name,status');
    expect(url.searchParams.get('status_view')).toBe('active');
    expect(url.searchParams.has('page_size')).toBe(false);
  });
});
