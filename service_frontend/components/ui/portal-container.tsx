'use client';

import * as React from 'react';

/**
 * Where dialogs, menus, popovers and other overlays render. Unset (the dashboard)
 * they go to `document.body` as Radix does by default. An installable package
 * (`packages/`) sets it to its own root element so that overlay content stays inside
 * the one scope its stylesheet applies to.
 */
const PortalContainerContext = React.createContext<HTMLElement | null>(null);

export const PortalContainerProvider = PortalContainerContext.Provider;

export function usePortalContainer(): HTMLElement | undefined {
  return React.useContext(PortalContainerContext) ?? undefined;
}
