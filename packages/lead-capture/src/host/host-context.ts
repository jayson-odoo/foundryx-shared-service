import { createContext, useContext } from 'react';
import type { LeadCaptureAccess } from '../types';

export interface HostValue {
  access: LeadCaptureAccess;
  language?: string;
  timeZone?: string;
}

export const HostContext = createContext<HostValue>({ access: { view: false, manage: false } });
export const useHost = () => useContext(HostContext);
