'use client';

import * as React from 'react';

/**
 * Where dialogs, alert dialogs, menus, popovers and tooltips render. Unset (the
 * dashboard) they go to `document.body` as Radix does by default, except tooltips,
 * which render in place. An installable package (`packages/`) sets it to an element
 * of its own, so that overlay content stays inside the one scope its stylesheet
 * applies to and out of any host ancestor that would move fixed-position content.
 */
const PortalContainerContext = React.createContext<HTMLElement | null>(null);

export const PortalContainerProvider = PortalContainerContext.Provider;

export function usePortalContainer(): HTMLElement | undefined {
  return React.useContext(PortalContainerContext) ?? undefined;
}
