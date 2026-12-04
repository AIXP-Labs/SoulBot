/**
 * Reconcile a final (non-partial) event's text with what already streamed as partial chunks (doc 67 §6).
 *  - a replay (the final text starts with the streamed text) contributes only its remainder;
 *  - a shared boundary (the final text starts with the last 3+ characters of the streamed text) contributes the part after it;
 *  - text that already streamed in full contributes nothing;
 *  - anything else is a rewritten snapshot (ACP contract): the streamed text stands, nothing is appended.
 */
export function remainingAfterPartial(partial: string, final: string): string {
  if (!partial) return final
  if (!final) return ''
  if (final.startsWith(partial)) return final.slice(partial.length)
  if (partial.endsWith(final) || partial.includes(final)) return ''
  const max = Math.min(partial.length, final.length)
  for (let k = max; k >= 3; k -= 1) {
    if (partial.endsWith(final.slice(0, k))) return final.slice(k)
  }
  return ''
}
