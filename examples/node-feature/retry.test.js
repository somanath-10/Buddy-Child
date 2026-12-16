import test from 'node:test';
import assert from 'node:assert/strict';
import { retry } from './retry.js';

test('returns the first successful result', async () => {
  assert.equal(await retry(async () => 42), 42);
});

test('retries and supplies one-based attempt numbers', async () => {
  const attempts = [];
  const result = await retry(async (attempt) => {
    attempts.push(attempt);
    if (attempt < 3) throw new Error('temporary');
    return 'ok';
  });
  assert.equal(result, 'ok');
  assert.deepEqual(attempts, [1, 2, 3]);
});

test('respects the configured attempt count and preserves the final error object', async () => {
  let calls = 0;
  const error = new Error('keep me');
  await assert.rejects(retry(async () => { calls++; throw error; }, { attempts: 2 }),
    (received) => received === error);
  assert.equal(calls, 2);
});

test('handles synchronous throws', async () => {
  let calls = 0;
  assert.equal(await retry(() => {
    if (++calls === 1) throw new Error('try again');
    return 'done';
  }), 'done');
});

test('retryWhen can prevent retrying a permanent error', async () => {
  let calls = 0;
  const error = new Error('permanent');
  await assert.rejects(retry(async () => { calls++; throw error; }, {
    retryWhen: (received, attempt) => {
      assert.equal(received, error);
      assert.equal(attempt, 1);
      return false;
    }
  }), (received) => received === error);
  assert.equal(calls, 1);
});

test('rejects invalid attempt counts before calling the function', async () => {
  for (const attempts of [0, -1, 1.5, Infinity, NaN, '3']) {
    await assert.rejects(retry(() => { throw new Error('must not run'); }, { attempts }), RangeError);
  }
});

test('waits between failed attempts when delayMs is specified', async () => {
  let calls = 0;
  const start = performance.now();
  await retry(async () => { if (++calls < 3) throw new Error('temporary'); }, { delayMs: 15 });
  assert.ok(performance.now() - start >= 20);
});
