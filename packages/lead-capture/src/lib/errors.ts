/** Errors are read by shape: a host's adapter may throw its own class. */
interface ErrorShape {
  status?: unknown;
  code?: unknown;
  detail?: unknown;
}

const messageIn = (value: unknown): string | null => {
  const text = (value as { message?: unknown } | null | undefined)?.message;
  return typeof text === 'string' && text ? text : null;
};

/** The service's own `{code, message}` when the failed call carried one, else the error's text. */
export function leadCaptureErrorMessage(err: unknown, fallback: string): string {
  if (!isAnswer(err)) return fallback;
  return messageIn((err as ErrorShape).detail) ?? messageIn(err) ?? fallback;
}

/** An error made from the server's answer (it has a status), not a crash. */
export function isAnswer(err: unknown): err is Error & { status: number; code: string | null } {
  return err instanceof Error && typeof (err as ErrorShape).status === 'number';
}

/** What `createKeyAdapter` throws: the service's `{error: {code, message}}`. */
export class LeadCaptureError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string | null,
  ) {
    super(message);
    this.name = 'LeadCaptureError';
  }
}
