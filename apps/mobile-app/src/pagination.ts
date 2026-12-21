// Keep only IDs and cursors for earlier pages, not stale display records.
type Stop = { cursor?: string; ids: string[] };
export type PageView<T> = {
  history: Stop[]; cursor?: string; next?: string; items: T[]; loaded: boolean;
};
export const emptyPage = <T>(): PageView<T> => ({ history: [], items: [], loaded: false });
export type Turn = 'previous' | 'refresh' | 'next';

export async function readPage<T>(
  view: PageView<T>, turn: Turn,
  fetchPage: (cursor?: string) => Promise<{ items: T[]; next_cursor?: string | null }>,
  getId: (item: T) => string,
): Promise<PageView<T>> {
  const movingBack = turn === 'previous';
  if ((turn === 'next' && !view.next) || (movingBack && !view.history.length)) return view;
  const history = movingBack ? view.history.slice(0, -1) : turn === 'next'
    ? [...view.history, { cursor: view.cursor, ids: view.items.map(getId) }] : view.history;
  const cursor = movingBack ? view.history.at(-1)?.cursor : turn === 'next' ? view.next : view.cursor;
  const page = await fetchPage(cursor);
  const seen = new Set(history.flatMap(stop => stop.ids));
  const items = page.items.filter(row => {
    const id = getId(row);
    if (seen.has(id)) return false;
    seen.add(id); return true;
  });
  const next = page.next_cursor ?? undefined;
  if (next && (!page.items.length || next !== getId(page.items[page.items.length - 1])
    || next === cursor || history.some(stop => stop.cursor === next))) {
    throw new Error('Invalid cursor from local Buddy.');
  }
  return { history, cursor, next, items, loaded: true };
}
