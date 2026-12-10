/**
 * Who started a run, in words an owner reads. The API keeps the raw values (`trigger.dev`, `admin-api`,
 * `github:<login>`, the reason `scheduled refresh` / `manual`): they stay in «Детали», never in the table.
 */
export function runInitiator(requestedBy: unknown, reason?: unknown): string {
  const by = typeof requestedBy === 'string' ? requestedBy.trim() : '';
  const why = typeof reason === 'string' ? reason.trim().toLowerCase() : '';
  if (by === 'trigger.dev' || why === 'scheduled refresh') return 'Автоматически';
  if (by === '' || by === 'admin-api' || by.toLowerCase() === 'manual') return 'Вручную';
  return by.replace(/^github:/i, '') || 'Вручную';
}
