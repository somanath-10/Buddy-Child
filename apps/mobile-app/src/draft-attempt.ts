// Session-scoped only. Never persist owner text or retry a request automatically.
export class DraftAttempt {
  private key: string | null = null;

  clear() { this.key = null; }

  async send<T>(newKey: () => string, prepare: (key: string) => Promise<T>): Promise<T> {
    const key = this.key ??= newKey();
    const result = await prepare(key);
    if (key === this.key) this.clear();
    return result;
  }
}
