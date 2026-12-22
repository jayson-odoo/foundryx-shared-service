import type { ReactNode } from 'react';
import { LeadCaptureRoot } from './context';
import type { LeadCaptureAdapter, LeadReceiverCalls } from './types';

const unused = (name: string) => () => Promise.reject(new Error(`${name} was not expected`));

/** Tests only: an adapter whose every call fails unless the test gives it. */
export function fakeAdapter(calls: Partial<LeadCaptureAdapter> = {}): LeadCaptureAdapter {
  return {
    listSources: unused('listSources'),
    allSources: unused('allSources'),
    disconnect: unused('disconnect'),
    createConnectSession: unused('createConnectSession'),
    listForms: unused('listForms'),
    formQuestions: unused('formQuestions'),
    saveFieldMap: unused('saveFieldMap'),
    getFields: unused('getFields'),
    saveFields: unused('saveFields'),
    ...calls,
  };
}

export function fakeReceivers(calls: Partial<LeadReceiverCalls> = {}): LeadReceiverCalls {
  return {
    list: async () => [],
    create: unused('create'),
    sendTest: unused('sendTest'),
    remove: unused('remove'),
    pullUrl: 'https://x.example.com/leads',
    ...calls,
  };
}

/** A `wrapper` for `render` / `renderHook`. */
export function inLeadCapture(adapter: LeadCaptureAdapter, manage = true) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <LeadCaptureRoot adapter={adapter} access={{ view: true, manage }}>
        {children}
      </LeadCaptureRoot>
    );
  };
}
