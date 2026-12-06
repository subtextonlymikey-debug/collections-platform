const VALID = /^[A-Za-z0-9._-]{1,128}$/;

/** Reuse a well-formed incoming request ID (set by Caddy), otherwise mint one. */
export function resolveRequestId(incoming: string | null): string {
  return incoming && VALID.test(incoming) ? incoming : crypto.randomUUID();
}
