// The server replays a definitive model failure for its key, so only a new key can start over.
// An open outcome keeps its key: a new one could start a second inference.
export function keepsDraftKey(error: unknown): boolean {
  const { status, code } = (error ?? {}) as { status?: unknown; code?: unknown };
  if (typeof status !== 'number' || typeof code !== 'string') return true;
  if (status === 0 || status === 429 || code === 'DRAFT_REQUEST_PENDING' || code === 'MODEL_CAPACITY_BUSY') return true;
  return status >= 500 && !code.startsWith('MODEL_');
}

// Session-scoped only. Never persist owner text or retry a request automatically.
export class DraftAttempt {
  private key: string | null = null;

  clear() { this.key = null; }

  async send<T>(newKey: () => string, prepare: (key: string) => Promise<T>): Promise<T> {
    const key = this.key ??= newKey();
    try {
      const result = await prepare(key);
      if (key === this.key) this.clear();
      return result;
    } catch (error) {
      if (key === this.key && !keepsDraftKey(error)) this.clear();
      throw error;
    }
  }
}
