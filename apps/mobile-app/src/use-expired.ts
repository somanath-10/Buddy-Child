import { useEffect, useState } from 'react';
import { expiryDelay } from './goal-watch';

// Re-render the open review when its deadline passes, without waiting for a server read.
export function useExpired(expiresAt: string, active = true): boolean {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const delay = active ? expiryDelay(expiresAt, now) : null;
    if (delay === null) return;
    const timeout = setTimeout(() => setNow(Date.now()), delay);
    return () => clearTimeout(timeout);
  }, [expiresAt, active, now]);
  return !(Date.parse(expiresAt) > Date.now());
}
