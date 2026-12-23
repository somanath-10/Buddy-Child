import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Buddy, ApiError, decisionMessage, reviewChoices } from '../src/api.ts';
import { boundedJson } from '../src/api-response.ts';
import { DraftAttempt } from '../src/draft-attempt.ts';

const p = '00000000-0000-4000-8000-000000000001';
const id = '00000000-0000-4000-8000-000000000002';
const actor = '00000000-0000-4000-8000-000000000003';
const goal = '00000000-0000-4000-8000-000000000004';
const hash = '0'.repeat(64);
const future = '2099-01-01T00:00:00Z';
const preview = {
  action: { schema_version: 2, action_id: id, project_id: p, goal_id: goal, task_id: 'verify',
    actor_scope_id: actor, plan_revision: 1, payload: { operation: 'fake_publish', target_id: 'demo', artifact_sha256: hash } },
  action_hash: hash, state: 'NEEDS_APPROVAL', version: 1, policy_version: 1,
  expires_at: future, outcome: 'NEEDS_APPROVAL', reason: 'requires_owner',
};
const json = (data, status = 200) => new Response(JSON.stringify(data), {
  status, headers: { 'Content-Type': 'application/json; charset=utf-8' },
});
const client = serve => new Buddy('a.b.c', serve);
const fail = status => error => error instanceof ApiError && error.status === status;
const dto = { intent: 'review_repository', target: 'demo', criteria: ['tests_pass'], constraints: { deploy: false } };
const draft = { ...dto, id, project_id: p, status: 'DRAFT', version: 1, ambiguities: [] };

test('native JSON rejects unsupported bodies before parsing; enforces bytes on streamed chunks', async () => {
  let reads = 0;
  for (const headers of [
    { 'content-type': 'text/plain' },
    { 'content-type': 'application/json-not-json' },
    { 'content-type': 'application/json', 'content-length': '72' },
    { 'content-type': 'application/json', 'content-length': '2e1' },
  ]) {
    await assert.rejects(boundedJson({ headers: new Headers(headers), get body() { reads++; } }, 8));
  }
  assert.equal(reads, 0);
  await assert.rejects(boundedJson({ headers: new Headers({ 'content-type': 'application/json' }), body: null }, 8));
  const raw = new TextEncoder().encode('"తే"');
  const stream = bytes => new ReadableStream({
    start(c) { c.enqueue(bytes.slice(0, 3)); c.enqueue(bytes.slice(3)); c.close(); },
  });
  const make = (bytes, extra = {}) => new Response(stream(bytes), { headers: { 'content-type': 'application/json', ...extra } });
  assert.equal(await boundedJson(make(raw), raw.length), 'తే');
  await assert.rejects(boundedJson(make(raw, { 'content-length': '1' }), raw.length - 1));
  await assert.rejects(boundedJson(make(new Uint8Array([34, 255, 34])), 8));
  await assert.rejects(boundedJson(make(new TextEncoder().encode('not JSON')), 8));
});

test('unexpected paged, scoped, malformed action or notification responses fail before use', async () => {
  const invalid = [
    [a => a.me(), { actor_id: 'unverified' }],
    [a => a.projects(), { items: [null], next_cursor: null }],
    [a => a.goals(p), { items: [], next_cursor: {} }],
    [a => a.intent(p, 'demo', 'k'), { ...draft, criteria: [{}] }, 201],
    [a => a.goal(p, goal), { ...draft, draft_id: id, id: goal, project_id: actor, created_at: future }],
    [a => a.actions(p, goal), { items: Array(7).fill({ action_id: id, state: 'APPROVED' }) }],
    [a => a.action(p, id), { ...preview, action: { ...preview.action, payload: { ...preview.action.payload, unknown: 'value' } } }],
    [a => a.action(p, id), { ...preview, action: { ...preview.action, project_id: actor } }],
    [a => a.notices(p), { items: [{ deliveries: [{}] }], next_cursor: null }],
    [a => a.read(p, id), { notification_id: null }],
    [a => a.commit(p, draft), { status: 'ok' }, 202],
    [a => a.cancel(p, { id: goal, version: 1 }), { status: 'CANCEL_REQUESTED', goal_id: id, version: 2 }, 202],
  ];
  for (const [call, data, status] of invalid) {
    await assert.rejects(call(client(async () => json(data, status))), fail(502));
  }
});

test('bounded app transport distinguishes a gateway identity denial from an ordinary 403', async () => {
  for (const [response, denied] of [
    [json({ code: 'IDENTITY_DENIED' }, 403), true],
    [json({ code: 'OTHER' }, 403), false], [json({ nested: { code: 'IDENTITY_DENIED' } }, 403), false],
    [new Response('{"code":"IDENTITY_DENIED"}', { status: 403 }), false],
    [json({ code: 'IDENTITY_DENIED', ignored: 'a'.repeat(4096) }, 403), false],
  ]) {
    await assert.rejects(client(async () => response).me(), e => fail(403)(e) && e.identityDenied === denied);
  }
});

test('changed review binding or displayed operation details block a decision without a POST', async () => {
  for (const changed of [
    { ...preview, action: { ...preview.action, task_id: 'other' } },
    { ...preview, action: { ...preview.action, goal_id: actor } },
    { ...preview, action: { ...preview.action, plan_revision: 2 } },
    { ...preview, action: { ...preview.action, payload: { ...preview.action.payload, target_id: 'other' } } },
  ]) {
    const calls = [];
    const api = client(async (_, init) => { calls.push(init.method); return json(changed); });
    await assert.rejects(api.decide(p, preview, 'approve'), fail(409));
    assert.deepEqual(calls, ['GET']);
  }
});

test('all three native decisions bind server acceptance to the submitted action, event, new version and state', async () => {
  for (const [choice, state] of [['approve', 'APPROVED'], ['decline', 'DENIED'], ['revoke', 'REVOKED']]) {
    const view = choice === 'revoke' ? { ...preview, state: 'APPROVED', version: 2 } : preview;
    let requests = 0;
    const api = client(async (url, init) => {
      requests++;
      if (init.method === 'GET') return json(view);
      assert.equal(init.method, 'POST');
      assert.equal(init.redirect, 'error');
      assert.equal(init.credentials, 'omit');
      assert.match(url, choice === 'revoke' ? /\/revoke\?/ : /\/approval\?/);
      const command = JSON.parse(init.body);
      assert.equal(command.decision, choice);
      assert.equal(command.action_hash, hash);
      const extra = choice === 'revoke' ? { effect_state: 'EXECUTING' } : {};
      return json({ action_id: id, approval_id: command.approval_id, state, version: view.version + 1, ...extra }, 202);
    });
    assert.equal((await api.decide(p, view, choice)).state, state);
    assert.equal(requests, 2);
  }
  // A revoke reply must say what the send had done, from the closed set only; others must not carry it.
  const approved = { ...preview, state: 'APPROVED', version: 2 };
  for (const [choice, view, changes] of [
    ['revoke', approved, {}], ['revoke', approved, { effect_state: 'STOPPED' }], ['revoke', approved, { effect_state: null }],
    ['approve', preview, { effect_state: 'NOT_STARTED' }],
  ]) {
    const state = choice === 'revoke' ? 'REVOKED' : 'APPROVED';
    const api = client(async (_, init) => init.method === 'GET' ? json(view) : json({
      action_id: id, approval_id: JSON.parse(init.body).approval_id, version: view.version + 1, state, ...changes,
    }, 202));
    await assert.rejects(api.decide(p, view, choice), fail(502));
  }
  for (const [changes, status] of [
    [{ action_id: goal }, 202], [{ approval_id: goal }, 202], [{ version: 1 }, 202],
    [{ extra_field: true }, 202], [{ state: 'DENIED' }, 202], [{}, 200],
  ]) {
    const api = client(async (_, init) => init.method === 'GET' ? json(preview) : json({
      action_id: id, approval_id: JSON.parse(init.body).approval_id, version: 2, state: 'APPROVED', ...changes,
    }, status));
    await assert.rejects(api.decide(p, preview, 'approve'), fail(502));
  }
});

test('draft preparation keeps one key across ambiguous and pending responses; success or edit starts a new attempt', async () => {
  const keys = [];
  let generated = 0;
  const attempt = new DraftAttempt();
  const keygen = () => 'fixture-key-' + ++generated;
  const api = client(async (_, init) => {
    keys.push(init.headers['Idempotency-Key']);
    assert.equal(init.method, 'POST');
    if (keys.length === 1 || keys.length === 5) throw Error('fixture transport interruption');
    if (keys.length === 2) return json({ code: 'DRAFT_REQUEST_PENDING' }, 409);
    return json(draft, 201);
  });
  const send = () => attempt.send(keygen, key => api.intent(p, 'fixture words', key));
  await assert.rejects(send(), fail(0));
  await assert.rejects(send(), e => fail(409)(e) && e.message.includes('pending'));
  assert.equal((await send()).id, id);
  await send();
  await assert.rejects(send(), fail(0)); attempt.clear(); // explicit edit, discard or session/scope reset
  await send();
  assert.deepEqual(keys, ['fixture-key-1','fixture-key-1','fixture-key-1','fixture-key-2','fixture-key-3','fixture-key-4']);
});

test('a definitive model failure starts a new draft key; capacity and dependency failures keep it', async () => {
  const keys = [];
  let generated = 0;
  const attempt = new DraftAttempt();
  const replies = [
    [503, 'MODEL_CAPACITY_BUSY', /nothing was started/], [503, 'DEPENDENCY_UNAVAILABLE', /did not accept/],
    [429, 'RATE_LIMITED', /Too many requests/], [503, 'MODEL_TIMEOUT', /new attempt/],
    [503, 'MODEL_OUTPUT_INVALID', /new attempt/], [409, 'IDEMPOTENCY_CONFLICT', /changed on the server/],
    [503, 'not a code', /did not accept/],
  ];
  const api = client(async (_, init) => {
    keys.push(init.headers['Idempotency-Key']);
    const [status, code] = replies[keys.length - 1];
    return json({ code, message: 'untrusted server text' }, status);
  });
  for (const [status, , message] of replies) {
    await assert.rejects(attempt.send(() => 'key-' + ++generated, key => api.intent(p, 'fixture words', key)),
      error => fail(status)(error) && message.test(error.message) && !error.message.includes('untrusted'));
  }
  assert.deepEqual(keys, ['key-1', 'key-1', 'key-1', 'key-1', 'key-2', 'key-3', 'key-4']);
});

test('a reached project spending cap says so instead of the server text', async () => {
  const api = client(async () => json({ code: 'MODEL_BUDGET_DENIED', message: 'untrusted server text' }, 503));
  await assert.rejects(api.intent(p, 'fixture words', 'key-1'),
    error => fail(503)(error) && /spending cap was reached/.test(error.message) && !error.message.includes('untrusted'));
});

test('a full project explains that waiting alone will not admit the goal', async () => {
  const api = client(async () => json({ code: 'GOAL_ADMISSION_FULL' }, 429));
  await assert.rejects(api.commit(p, draft),
    error => fail(429)(error) && error.code === 'GOAL_ADMISSION_FULL' && /must finish or be cancelled.*waiting alone/.test(error.message));
});

test('an unreadable or mismatched receipt is dropped without hiding the exact action', async () => {
  const held = { action_id: id, action_hash: hash, state: 'NOT_STARTED', updated_at: null, receipt_digest: null, attempt_no: null };
  for (const changes of [{ action_id: goal }, { action_hash: '1'.repeat(64) }, { state: 'SUCCEEDED' }, { attempt_no: 1 }]) {
    const api = client(async url => json(url.includes('/receipt?') ? { ...held, ...changes } : preview));
    assert.deepEqual(await api.review(p, id, goal), { action: preview, receipt: null });
  }
  for (const [status, code, denied] of [[500, 'INTERNAL_ERROR', false], [401, 'IDENTITY_DENIED', true], [403, 'IDENTITY_DENIED', true]]) {
    const api = client(async url => url.includes('/receipt?') ? json({ code }, status) : json(preview));
    if (denied) await assert.rejects(api.review(p, id, goal), fail(status));
    else assert.equal((await api.review(p, id, goal)).receipt, null);
  }
  const ok = client(async url => json(url.includes('/receipt?') ? held : preview));
  assert.deepEqual(await ok.review(p, id, goal), { action: preview, receipt: held });
  await assert.rejects(ok.review(p, id, actor), fail(502));
});

test('owner reads and goal mutations accept gateway-shaped fixtures without touching a service', async () => {
  const unit = { ...dto, id: goal, project_id: p, draft_id: id, version: 1, status: 'COMMITTED', created_at: future };
  const summary = { action_id: id, state: 'NEEDS_APPROVAL', action_hash: hash, version: 1, plan_revision: 1 };
  const notification = {
    schema_version: 2, notification_id: id, project_id: p, template_id: 'goal_progress', subject_kind: 'progress', subject_ref: goal,
    goal_id: goal, goal_status: 'RUNNING', priority: 'P2', read_at: null,
    deliveries: [{ channel: 'in_app', state: 'SENT', attempts: 1, error_code: null }],
  };
  const page = item => ({ items: [item], next_cursor: null });
  const scenarios = [
    [a => a.me(), { actor_id: actor }],
    [a => a.projects(), page({ id: p, name: 'Demo' })],
    [a => a.goals(p), page(unit)], [a => a.goal(p, goal), unit],
    [a => a.intent(p, 'demo', 'demo-attempt'), draft, 201],
    [a => a.commit(p, draft), { goal_id: goal }, 202],
    [a => a.actions(p, goal), { items: [summary] }],
    [a => a.cancel(p, unit), { status: 'CANCEL_REQUESTED', goal_id: goal, version: 2 }, 202],
    [a => a.notices(p), page(notification)], [a => a.read(p, id), { ...notification, read_at: future }],
  ];
  for (const [request, data, status] of scenarios) {
    assert.deepEqual(await request(client(async () => json(data, status))), data);
  }
  const base = { installation_id: 'fixture', repository_id: 'demo', base_sha: 'a'.repeat(40) };
  const branch = 'buddy/' + '1'.repeat(32) + '/r1';
  for (const op of [
    { ...base, operation: 'github.publish_branch', branch, commit_sha: 'b'.repeat(40), artifact_sha256: hash },
    { ...base, operation: 'github.create_pull_request', head_branch: branch, head_sha: 'b'.repeat(40), base_branch: 'main', title: 'Demo', body: '' },
  ]) {
    const view = { ...preview, action: { ...preview.action, payload: op } };
    assert.deepEqual(await client(async () => json(view)).action(p, id), view);
  }
});

test('a revoke tells the owner whether the send had already started', () => {
  assert.equal(decisionMessage({ state: 'REVOKED', effect_state: 'EXECUTING' }),
    'Approval revoked, but the send had already started; check the receipt.');
  assert.match(decisionMessage({ state: 'REVOKED', effect_state: 'SUCCEEDED' }), /already finished; check the receipt/);
  assert.match(decisionMessage({ state: 'REVOKED', effect_state: 'UNKNOWN' }), /not known yet; check the receipt/);
  assert.equal(decisionMessage({ state: 'REVOKED', effect_state: 'NOT_STARTED' }), 'Approval revoked before any send started.');
  assert.match(decisionMessage({ state: 'REVOKED', effect_state: 'FAILED' }), /no effect, and no new send will start/);
  assert.equal(decisionMessage({ state: 'APPROVED' }), 'Server decision: APPROVED. Execution remains separate.');
});

test('native revoke is withheld only by a receipt that proves success, and never outlives the approval', () => {
  const approved = { ...preview, state: 'APPROVED' };
  assert.deepEqual(reviewChoices(preview, null), ['approve', 'decline']);
  assert.deepEqual(reviewChoices(approved, null), ['revoke']);
  assert.deepEqual(reviewChoices(approved, { state: 'UNKNOWN' }), ['revoke']);
  assert.deepEqual(reviewChoices(approved, { state: 'SUCCEEDED' }), []);
  for (const view of [preview, approved]) assert.deepEqual(reviewChoices({ ...view, expires_at: '2020-01-01T00:00:00Z' }, null), []);
});

test('native approval notice resolves the exact review and receipt without reading or deciding the notice', async () => {
  const selected = { schema_version: 2, notification_id: actor, project_id: p,
    template_id: 'action_approval', subject_kind: 'action_approval', subject_ref: id,
    priority: 'P0', goal_id: goal, goal_status: 'WAITING_OWNER', read_at: null, deliveries: [] };
  const receipt = { action_id: id, action_hash: hash, state: 'NOT_STARTED', receipt_digest: null,
    updated_at: null, attempt_no: null };
  const calls = [];
  let given = preview, confirmed = receipt;
  const api = client(async (url, init) => {
    const u = new URL(url);
    calls.push([u.pathname, u.searchParams.get('project_id'), init.method]);
    return json(u.pathname.endsWith('/receipt') ? confirmed : given);
  });
  assert.deepEqual(await api.reviewNotice(p, selected), { action: preview, receipt });
  assert.deepEqual(calls, [
    ['/api/v1/actions/' + id, p, 'GET'],
    ['/api/v1/actions/' + id + '/receipt', p, 'GET'],
  ]);
  calls.length = 0;
  for (const bad of [
    { ...selected, project_id: goal }, { ...selected, subject_ref: 'bad' },
    { ...selected, subject_kind: 'owner_question' },
    { ...selected, template_id: 'owner_question', subject_kind: 'owner_question' },
  ]) await assert.rejects(api.reviewNotice(p, bad), fail(409));
  assert.deepEqual(calls, []);
  for (const bad of [{ action_id: actor }, { goal_id: actor }, { project_id: actor }]) {
    given = { ...preview, action: { ...preview.action, ...bad } };
    await assert.rejects(api.reviewNotice(p, selected), fail(502));
  }
  given = preview;
  confirmed = { ...receipt, action_hash: 'f'.repeat(64) };
  assert.deepEqual(await api.reviewNotice(p, selected), { action: preview, receipt: null });
  assert(calls.every(([, , method]) => method === 'GET'));
});

test('native only disambiguates action labels when several actions share the same state', async () => {
  const { actionReviewLabel } = await import('../src/api.ts');
  const action = { action_id: id, state: 'NEEDS_APPROVAL' };
  assert.equal(actionReviewLabel(action, 1, 0), 'Review exact action · NEEDS_APPROVAL');
  assert.notEqual(actionReviewLabel(action, 2, 0), actionReviewLabel({ ...action, action_id: actor }, 2, 1));
});

test('native preflight options reject foreign or malformed scope and explain unsupported exact drafts', async () => {
  const { goalCommitIssue } = await import('../src/api.ts');
  const allowed = { project_id: p, intent: 'review_repository', targets: ['demo'], criteria: ['manifest_present', 'tests_pass'] };
  let value = allowed, status = 200;
  const optionsClient = client(async (url, init) => {
    const u = new URL(url);
    assert.equal(u.pathname, '/api/v1/goal-commit-options');
    assert.equal(u.searchParams.get('project_id'), p);
    assert.equal(init.method, 'GET');
    return json(value, status);
  });
  const verified = await optionsClient.goalCommitOptions(p);
  assert.equal(goalCommitIssue(verified, { ...draft, target: 'DEMO' }), null);
  for (const fields of [
    { intent: 'explain' }, { target: 'elsewhere' }, { criteria: [] },
    { criteria: ['other'] }, { criteria: ['tests_pass', 'manifest_present'] },
  ]) assert.equal(typeof goalCommitIssue(verified, { ...draft, ...fields }), 'string');
  for (const bad of [{ ...allowed, project_id: goal }, { ...allowed, targets: ['unsafe/path'] }, { ...allowed, criteria: [true] }]) {
    value = bad;
    await assert.rejects(optionsClient.goalCommitOptions(p), fail(502));
  }
  status = 404;
  value = { code: 'MISSING' };
  await assert.rejects(optionsClient.goalCommitOptions(p), fail(404));

  const rejectedCommit = client(async (url, init) => {
    assert.equal(new URL(url).pathname, '/api/v1/goals');
    assert.equal(init.method, 'POST');
    return json({ code: 'GOAL_TARGET_UNAVAILABLE' }, 409);
  });
  await assert.rejects(rejectedCommit.commit(p, draft), { status: 409, message: /repository target/ });
});
