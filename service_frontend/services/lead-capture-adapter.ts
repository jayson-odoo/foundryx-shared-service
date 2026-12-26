/**
 * This app's side of `@foundryx/lead-capture`: the staff routes under the
 * signed-in session. Another host builds the same adapter with the package's
 * `createKeyAdapter`.
 */
import type { LeadCaptureAdapter } from '@foundryx/lead-capture/types';
import { leadCaptureService, leadsPullUrl } from './lead-capture-service';
import { leadCaptureSourcesService } from './lead-capture-sources-service';

export const staffLeadCaptureAdapter: LeadCaptureAdapter = {
  countsLeads: true,
  listSources: (query) => leadCaptureSourcesService.listSources(query),
  allSources: () => leadCaptureService.listSources(),
  disconnect: (sourceId) => leadCaptureSourcesService.disconnect(sourceId),
  createConnectSession: async ({ returnOrigin, ...input }) => ({
    url: await leadCaptureSourcesService.wizardUrl(returnOrigin, input),
  }),
  importExisting: (sourceId) => leadCaptureSourcesService.importExisting(sourceId),
  channels: () => leadCaptureSourcesService.channels(),
  listForms: (sourceId) => leadCaptureService.listForms(sourceId),
  formQuestions: (sourceId, formId) => leadCaptureService.formQuestions(sourceId, formId),
  saveFieldMap: (sourceId, formId, map) => leadCaptureService.saveFieldMap(sourceId, formId, map),
  getFields: () => leadCaptureService.getFields(),
  saveFields: (fields) => leadCaptureService.saveFields(fields),
  receivers: {
    list: () => leadCaptureService.listReceivers(),
    create: (url, events) => leadCaptureService.createReceiver(url, events),
    sendTest: (receiverId) => leadCaptureService.sendTestPush(receiverId),
    remove: (ids) => leadCaptureService.removeReceivers(ids),
    pullUrl: leadsPullUrl(),
  },
};
