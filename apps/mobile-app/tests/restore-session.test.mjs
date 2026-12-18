import assert from 'node:assert/strict';
import { test } from 'node:test';
import { checkSavedSession, shouldForgetSession } from '../src/restore-session.ts';

const statusOf = error => error.status;

test('a temporary offline restore can retry the same saved session without exposing its data early', async () => {
  const saved = 'fixture-saved-bearer';
  const read = async () => saved;
  const attempts = [];
  const failure = Object.assign(new Error('offline'), { status: 0 });
  const verified = { projects: [{ id: 'synthetic' }] };
  const verify = async bearer => {
    attempts.push(bearer);
    if (attempts.length === 1) throw failure;
    return verified;
  };

  assert.deepEqual(await checkSavedSession(read, verify, statusOf), { status: 'retry', error: failure });
  assert.deepEqual(await checkSavedSession(read, verify, statusOf), { status: 'ready', value: verified });
  assert.deepEqual(attempts, [saved, saved]);
});

test('only 401 returned while verifying the saved session means expired', async () => {
  for (const status of [400, 401, 403, 429, 503]) {
    const error = Object.assign(new Error('fixture verification failed'), { status });
    assert.deepEqual(
      await checkSavedSession(async () => 'fixture-saved-bearer', async () => { throw error; }, statusOf),
      { status: status === 401 ? 'expired' : 'retry', error },
    );
  }
  // An unknown, manually pasted token must not erase a different saved token.
  assert.equal(shouldForgetSession(401, false), false);
  assert.equal(shouldForgetSession(401, true), true);
});

test('no saved bearer or a secure-store failure never calls the verifier', async () => {
  const verify = async () => assert.fail('no bearer to verify');
  const error = Object.assign(new Error('secure-store unavailable'), { status: 401 });
  assert.deepEqual(await checkSavedSession(async () => null, verify, statusOf), { status: 'empty' });
  assert.deepEqual(await checkSavedSession(async () => { throw error; }, verify, statusOf), { status: 'retry', error });
});
