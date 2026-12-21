import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Buddy, ApiError } from '../src/api.ts';
import { checkSavedSession, shouldForgetSession } from '../src/restore-session.ts';

const apiFailure = error => error;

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

  assert.deepEqual(await checkSavedSession(read, verify, apiFailure), { status: 'retry', error: failure });
  assert.deepEqual(await checkSavedSession(read, verify, apiFailure), { status: 'ready', value: verified });
  assert.deepEqual(attempts, [saved, saved]);
});

test('only a definite identity denial while verifying the saved session means expired', async () => {
  for (const [status, identityDenied, expired] of [
    [400, false, false], [401, false, true], [403, true, true], [403, false, false],
    [403, undefined, false], [429, false, false], [503, false, false],
  ]) {
    const error = Object.assign(new Error('fixture verification failed'), { status, identityDenied });
    assert.deepEqual(
      await checkSavedSession(async () => 'fixture-saved-bearer', async () => { throw error; }, apiFailure),
      { status: expired ? 'expired' : 'retry', error },
    );
  }
  // An unknown, manually pasted token must not erase a different saved token.
  assert.equal(shouldForgetSession({ status: 401 }, false), false);
  assert.equal(shouldForgetSession({ status: 403, identityDenied: true }, false), false);
  assert.equal(shouldForgetSession({ status: 401 }, true), true);
});

test('no saved bearer or a secure-store failure never calls the verifier', async () => {
  const verify = async () => assert.fail('no bearer to verify');
  const error = Object.assign(new Error('secure-store unavailable'), { status: 401 });
  assert.deepEqual(await checkSavedSession(async () => null, verify, apiFailure), { status: 'empty' });
  assert.deepEqual(await checkSavedSession(async () => { throw error; }, verify, apiFailure), { status: 'retry', error });
});

test('saved-session restore trusts only the gateway identity-denial response, not ordinary forbidden or text', async () => {
  for (const [status, type, body, expected] of [
    [401, 'application/json', '{}', 'expired'],
    [403, 'application/json', '{"code":"IDENTITY_DENIED"}', 'expired'],
    [403, 'application/json', '{"code":"ORIGIN_DENIED","message":"IDENTITY_DENIED"}', 'retry'],
    [403, 'text/plain', '{"code":"IDENTITY_DENIED"}', 'retry'],
    [403, 'application/json', '{"code":"IDENTITY_DENIED"', 'retry'],
    [503, 'application/json', '{"code":"IDENTITY_DENIED"}', 'retry'],
  ]) {
    let checked = 0;
    const transport = async url => {
      assert.equal(new URL(url).pathname, '/api/v1/me');
      checked++;
      return new Response(body, { status, headers: { 'Content-Type': type } });
    };
    const result = await checkSavedSession(
      async () => 'a.b.c', token => new Buddy(token, transport).me(),
      error => error instanceof ApiError ? error : undefined,
    );
    assert.equal(checked, 1);
    assert.equal(result.status, expected);
  }
});
