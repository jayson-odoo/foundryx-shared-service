'use client';

import { createContext, Fragment, useContext, useMemo, type ReactNode } from 'react';
import { mergeMessages, type LeadCaptureMessages } from './messages';
import { Shell } from './shell';
import type { LeadCaptureAccess, LeadCaptureAdapter, LeadCaptureProps } from './types';

interface LeadCaptureValue {
  adapter: LeadCaptureAdapter;
  access: LeadCaptureAccess;
  words: LeadCaptureMessages;
}

const Context = createContext<LeadCaptureValue | null>(null);

export function useLeadCapture(): LeadCaptureValue {
  const value = useContext(Context);
  if (!value) throw new Error('A lead capture screen needs its LeadCaptureRoot.');
  return value;
}

export type LeadCaptureRootProps = LeadCaptureProps & {
  title?: string | ((words: LeadCaptureMessages) => string);
  children: ReactNode;
};

/** Every screen's outer element: the adapter, the words and the access check. */
export function LeadCaptureRoot(props: LeadCaptureRootProps) {
  const { adapter, access, messages, title, hideHeader, children, company } = props;
  const { view, manage } = access;
  const value = useMemo(
    () => ({ adapter, access: { view, manage }, words: mergeMessages(messages) }),
    [adapter, view, manage, messages],
  );
  const heading = typeof title === 'function' ? title(value.words) : title;
  return (
    <Context.Provider value={value}>
      <Shell
        adapter={adapter}
        access={value.access}
        language={props.language}
        timeZone={props.timeZone}
        className={props.className}
      >
        {!hideHeader && heading ? <h1 className="mb-4 font-heading text-xl font-semibold text-foreground">{heading}</h1> : null}
        {view ? (
          <Fragment key={company?.id}>{children}</Fragment>
        ) : (
          <p className="text-sm text-muted-foreground">{value.words.noAccess}</p>
        )}
      </Shell>
    </Context.Provider>
  );
}
