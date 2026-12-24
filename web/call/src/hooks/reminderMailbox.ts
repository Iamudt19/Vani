// A local bearer capability, granted appointments only after verification.
let current = '';
export function reminderMailbox(): string {
  if (current) return current;
  try {
    const saved = localStorage.getItem('vani.reminderMailbox');
    if (saved && /^[a-f0-9-]{36}$/.test(saved)) current = saved;
  } catch { /* Private browsing may disable storage; keep a tab-local inbox. */ }
  if (!current) {
    current = crypto.randomUUID();
    try { localStorage.setItem('vani.reminderMailbox', current); } catch { /* Tab-local fallback. */ }
  }
  return current;
}
