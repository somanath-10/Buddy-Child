import assert from 'node:assert/strict';
import { test } from 'node:test';
import { canCancel, expiryDelay, shouldWatchGoal, watchDelay } from '../src/goal-watch.ts';

test('only an unfinished goal in the foreground is watched, and never during a decision or request', () => {
  const open = { foreground: true, busy: false, deciding: false, status: 'EXECUTING' };
  assert.equal(shouldWatchGoal(open), true);
  for (const change of [{ foreground: false }, { busy: true }, { deciding: true }, { status: undefined },
    { status: 'COMPLETED' }, { status: 'REQUIRES_REVIEW' }]) assert.equal(shouldWatchGoal({ ...open, ...change }), false);
});

test('failed watch reads back off to one a minute', () => {
  assert.deepEqual([0, 1, 2, 3, 50].map(watchDelay), [15_000, 30_000, 60_000, 60_000, 60_000]);
});

test('cancellation is offered only while a goal can still be stopped', () => {
  assert.equal(canCancel('WAITING_OWNER'), true);
  for (const status of ['CANCEL_REQUESTED', 'CANCELLED', 'COMPLETED', 'PARTIAL']) assert.equal(canCancel(status), false);
});

test('a shown deadline schedules one render just after it passes', () => {
  const now = Date.parse('2030-01-01T00:00:00Z');
  assert.equal(expiryDelay('2030-01-01T00:00:05Z', now), 5001);
  assert.equal(expiryDelay('2030-01-01T00:00:00Z', now), null);
  assert.equal(expiryDelay('2099-01-01T00:00:00Z', now), 2_000_000_000);
  assert.equal(expiryDelay('not a date', now), null);
});
