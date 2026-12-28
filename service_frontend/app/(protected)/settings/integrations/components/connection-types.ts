/** Every connection type's name; `type_label` in the backend's integration_service.py says the same. */
const CONNECTION_TYPE_LABELS: Record<string, string> = {
  email: 'Email',
  storage: 'Storage',
  llm: 'LLM',
  erp: 'ERP',
  image_registry: 'App image',
  payment: 'Payment',
  consumer: 'Consumer',
  calendar: 'Calendar',
  meeting_bot: 'Meeting bot',
  migration: 'Migration',
  scm: 'Source control',
  catalogue: 'Catalogue',
  google_forms: 'Google Forms',
  autocount_servers: 'AutoCount',
};

/** A connection type in words; one nobody named yet reads as its key in words, never the raw key. */
export function connectionTypeLabel(type: string): string {
  const words = type.replaceAll('_', ' ');
  return CONNECTION_TYPE_LABELS[type] ?? words.charAt(0).toUpperCase() + words.slice(1);
}
