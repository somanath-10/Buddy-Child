// Only the latest foreground read for the rendered owner view may publish.
export class ForegroundFence {
  private scope = 0;
  private read = 0;

  advance(): number {
    return ++this.scope;
  }

  start(scope: number): (() => boolean) | null {
    if (scope !== this.scope) return null;
    const read = ++this.read;
    return () => scope === this.scope && read === this.read;
  }
}

export function foregroundFailure(status: number | undefined, current: boolean) {
  if (!current) return 'ignore';
  return status === 401 ? 'expire-session' : 'warn';
}
