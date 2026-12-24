'use client';

import * as React from 'react';

/**
 * Where dialogs, alert dialogs, popovers and tooltips render. Unset (the
 * dashboard) dialogs and popovers go to `document.body` as Radix does by
 * default and tooltips render in place. The installable workflow
 * builder sets it to a `.fx-wfb` element of its own on the page body, so that
 * overlay content stays inside the scope its stylesheet applies to and out of
 * any host ancestor that would move fixed-position content.
 */
const PortalContainerContext = React.createContext<HTMLElement | null>(null);

export const PortalContainerProvider = PortalContainerContext.Provider;

export function usePortalContainer(): HTMLElement | undefined {
  return React.useContext(PortalContainerContext) ?? undefined;
}
