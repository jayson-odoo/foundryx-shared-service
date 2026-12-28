import { describe, expect, it } from 'vitest';
import { connectionTypeLabel } from './connection-types';

/** F624: the same words as `type_label` in the backend's integration_service.py (tests/test_connections_list.py). */
describe('connectionTypeLabel', () => {
  it.each([
    ['email', 'Email'],
    ['llm', 'LLM'],
    ['erp', 'ERP'],
    ['payment', 'Payment'],
    ['scm', 'Source control'],
    ['meeting_bot', 'Meeting bot'],
    ['image_registry', 'App image'],
    ['google_forms', 'Google Forms'],
    ['autocount_servers', 'AutoCount'],
    ['some_new_type', 'Some new type'],
  ])('says %s as %s', (key, words) => {
    expect(connectionTypeLabel(key)).toBe(words);
  });
});
