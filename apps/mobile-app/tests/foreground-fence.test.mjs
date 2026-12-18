import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ForegroundFence, foregroundFailure } from '../src/foreground-fence.ts';

test('a previous owner view cannot publish or start another refresh', () => {
  const fence = new ForegroundFence();
  const oldRead = fence.start(0);
  const newScope = fence.advance();
  const newRead = fence.start(newScope);

  assert.equal(oldRead(), false);
  assert.equal(fence.start(0), null);
  assert.equal(newRead(), true);
});

test('the newest resume wins within one scope, and an explicit request supersedes it', () => {
  const fence = new ForegroundFence();
  const firstResume = fence.start(0);
  const secondResume = fence.start(0);

  assert.equal(firstResume(), false);
  assert.equal(secondResume(), true);
  fence.advance();
  assert.equal(secondResume(), false);
});

test('only a current unauthorized read requests session removal', () => {
  const fence = new ForegroundFence();
  const expiredSession = fence.start(0);
  assert.equal(foregroundFailure(401, expiredSession()), 'expire-session');

  const nextScope = fence.advance();
  const newSession = fence.start(nextScope);
  assert.equal(foregroundFailure(401, expiredSession()), 'ignore');
  assert.equal(foregroundFailure(0, newSession()), 'warn');
  assert.equal(foregroundFailure(403, newSession()), 'warn');
  assert.equal(foregroundFailure(undefined, newSession()), 'warn');
});
