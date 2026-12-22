import { render } from '@testing-library/react';
import type { ReactElement } from 'react';
import { BuilderAdapterProvider, type BuilderAdapter } from './builder-adapter';

/** An adapter whose every call answers nothing; a test overrides the part it exercises. */
export function testAdapter(overrides: Partial<BuilderAdapter> = {}): BuilderAdapter {
  return {
    workflows: { listRuns: async () => ({ data: [], total: 0, page: 0 }), getRun: async () => null },
    templates: {
      getTemplate: async () => null,
      listContexts: async () => [],
      preview: async () => ({ subject: '', html: '', text: '' }),
    },
    isModuleActive: () => true,
    notifyError: () => {},
    formatDateTime: (iso) => iso ?? '',
    ...overrides,
  };
}

export function renderWithAdapter(ui: ReactElement, overrides: Partial<BuilderAdapter> = {}) {
  const adapter = testAdapter(overrides);
  const wrap = (node: ReactElement) => <BuilderAdapterProvider adapter={adapter}>{node}</BuilderAdapterProvider>;
  const result = render(wrap(ui));
  return { ...result, rerender: (next: ReactElement) => result.rerender(wrap(next)) };
}
