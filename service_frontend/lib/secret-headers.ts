/** Secret headers of the HTTP request step (ecohub-nextjs #1486). */
import type { WorkflowDefinition, WorkflowKeyValue } from '@/types/workflows';

/** Header names whose value is usually a credential. */
const SENSITIVE_NAME = /auth|api[-_]?key|token|secret|password|cookie/i;

/** A header that holds a typed-in credential anyone can read: a sensitive name,
 * a value of its own (not a merge token) and no secret reference. */
export function isReadableToken(row: WorkflowKeyValue): boolean {
  const value = typeof row.value === 'string' ? row.value.trim() : '';
  return !row.secretId && !!value && !value.includes('{{') && SENSITIVE_NAME.test(row.key);
}

export function holdsReadableToken(definition: WorkflowDefinition): boolean {
  return definition.nodes.some((node) => {
    if (node.type !== 'http.request') return false;
    const rows = node.config.headers;
    return Array.isArray(rows) && (rows as WorkflowKeyValue[]).some(isReadableToken);
  });
}

/** The host a secret would be saved for, or `null` when the URL does not name
 * one yet (empty, not https, or filled in at run time). */
export function secretHost(url: string): string | null {
  const typed = url.trim();
  const authority = /^https:\/\/([^/?#]*)/i.exec(typed)?.[1];
  if (!authority || authority.includes('{{')) return null;
  try {
    return new URL(`https://${authority}`).hostname.toLowerCase().replace(/\.$/, '');
  } catch {
    return null;
  }
}
