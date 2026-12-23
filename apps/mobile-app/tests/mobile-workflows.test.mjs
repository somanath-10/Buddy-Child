import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ApiError, Buddy } from '../src/api.ts';
import { emptyPage, readPage } from '../src/pagination.ts';
import { ForegroundFence } from '../src/foreground-fence.ts';

const id = i => '00000000-0000-4000-8000-' + String(i).padStart(12, '0');
const p = id(1), goalId = id(2), draftId = id(3), questionId = id(4), answerId = id(5);
const tomorrow = '2099-02-01T00:00:00Z';
const fields = { intent: 'review_repository', target: 'demo', criteria: ['Review the code'], constraints: { deploy: false } };
const goal = { ...fields, id: goalId, project_id: p, draft_id: draftId, status: 'WAITING_OWNER', version: 2, created_at: tomorrow };
const question = {
  schema_version: 2, question_id: questionId, project_id: p, goal_id: goalId, task_id: null,
  plan_revision: 1, kind: 'clarification', question_text_ref: 'clarify_fixture_scope', choice_ids: [],
  expires_at: tomorrow, state: 'OPEN', version: 1, decision_digest: 'a'.repeat(64),
};
const key = 'native-q:fixture-attempt';
const json = (value, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'content-type': 'application/json' } });
const fail = status => error => error instanceof ApiError && error.status === status;
const identity = x => x;

test('keyset visits three pages through inserts, deletes and duplicate IDs, refreshes in place and walks back', async () => {
  let rows = [2,4,6,8,10,12], requests = [];
  const server = async cursor => {
    requests.push(cursor);
    const after = cursor === undefined ? 0 : +cursor;
    const later = rows.filter(num => num > after);
    const items = later.slice(0,2).map(String);
    return { items: items.flatMap(x => [x, x]), next_cursor: later.length > 2 ? items.at(-1) : null };
  };
  const read = (v, turn) => readPage(v, turn, server, identity);
  let view = await read(emptyPage(), 'refresh');
  assert.deepEqual(view.items,['2','4']);
  rows = [1,2,5,6,8,9,10,12]; // remove cursor 4, insert before and after its anchor
  view = await read(view,'next');
  assert.deepEqual(view.items,['5','6']);
  view = await read(view,'next');
  assert.deepEqual(view.items,['8','9']);
  rows = rows.filter(n => n !== 8);
  view = await read(view,'refresh');
  assert.deepEqual(view.items,['9','10']);
  view = await read(view,'next'); assert.deepEqual(view.items,['12']);
  assert.equal(await read(view,'next'),view);
  rows = rows.filter(n => n <= 10);
  view = await read(view,'refresh'); assert.deepEqual(view.items,[]);
  assert.equal(view.loaded,true);
  view = await read(view,'previous'); assert.deepEqual(view.items,['9','10']);
  view = await read(view,'previous'); assert.deepEqual(view.items,['5','6']);
  view = await read(view,'previous'); assert.deepEqual(view.items,['1','2']);
  assert.equal(await read(view,'previous'),view);
  assert.deepEqual(requests,[undefined,'4','6','6','10','10','6','4',undefined]);
});

test('pages keep the server order when newer rows come first', async () => {
  const rows = ['9','3','7','1'];
  const server = async cursor => {
    const start = cursor === undefined ? 0 : rows.indexOf(cursor) + 1;
    const items = rows.slice(start,start + 2);
    return { items, next_cursor: start + 2 < rows.length ? items.at(-1) : null };
  };
  let view = await readPage(emptyPage(),'refresh',server,identity);
  assert.deepEqual(view.items,['9','3']);
  view = await readPage(view,'next',server,identity); assert.deepEqual(view.items,['7','1']);
});

test('failures and cursor cycles never overwrite the previous page; an overlap does not render twice', async () => {
  const get = (view,turn,items,next_cursor) => readPage(view,turn,async () => ({items,next_cursor}),identity);
  const first = await get(emptyPage(),'refresh',['a','b'],'b');
  const second = await get(first,'next',['a','c'],'c');
  assert.deepEqual(second.items,['c']);
  for (const [items, cursor] of [[[],'x'],[['a'],'missing'],[['c'],'c'],[['b'],'b']]) {
    await assert.rejects(get(second,'next',items,cursor));
  }
  await assert.rejects(readPage(second,'next',async () => { throw new Error('offline'); },identity));
  assert.deepEqual(second.items,['c']);
});

test('resetting project while a foreground page read is pending cannot publish the old scope', async () => {
  const fence = new ForegroundFence();
  const valid = fence.start(0);
  let release;
  const gate = new Promise(r => { release = r; });
  let visible = emptyPage();
  const old = readPage(visible,'refresh',async () => { await gate; return { items:['private-old-project'],next_cursor:null }; },identity)
    .then(result => { if (valid()) visible = result; });
  fence.advance(); visible = emptyPage();
  visible = await readPage(visible,'refresh',async () => ({ items:['new-project'],next_cursor:null }),identity);
  release(); await old;
  assert.deepEqual(visible.items,['new-project']); assert.deepEqual(visible.history,[]);
});

test('projects/goals use cursor, notifications use after, and goal questions are bounded and scoped', async () => {
  const requests = [];
  const api = new Buddy('a.b.c',async (url,init) => {
    const u = new URL(url); requests.push([u.pathname,u.searchParams,init.method]);
    return json(u.pathname.endsWith('/questions') ? { items:[question] } : { items:[],next_cursor:null });
  });
  await api.projects(questionId); await api.goals(p,questionId); await api.notices(p,questionId);
  assert.equal((await api.questions(p,goalId)).items.length,1);
  for (const [i,path] of ['/projects','/goals','/notifications','/goals/' + goalId + '/questions'].entries()) {
    const [route,params,method] = requests[i];
    assert.equal(route,'/api/v1' + path); assert.equal(method,'GET');
    if (i<3) {
      assert.equal(params.get(i === 2 ? 'after':'cursor'),questionId);
      assert.equal(params.get(i === 2 ? 'cursor':'after'),null);
      assert.equal(params.get('limit'),'20');
    }
    if (i>0) assert.equal(params.get('project_id'),p);
  }
  // A notice's question is loaded by its own id and must belong to the notice's goal.
  const exact = new Buddy('a.b.c',async url => {
    assert.equal(new URL(url).pathname,'/api/v1/questions/' + questionId); return json(question);
  });
  assert.equal((await exact.question(p,goalId,questionId)).question_id,questionId);
  await assert.rejects(exact.question(p,id(7),questionId),fail(502));
  for (const invalid of [
    {items:Array(4).fill(question)}, {items:[{...question,project_id:id(7)}]},
    {items:[{...question,goal_id:id(7)}]}, {items:[{...question,kind:'choice',choice_ids:['a','a']}]},
    {items:[{...question,choice_ids:['unexpected']}]}, {items:[question],next_cursor:questionId},
  ]) {
    const bad = new Buddy('a.b.c',async () => json(invalid)); await assert.rejects(bad.questions(p,goalId),fail(502));
  }
});

test('edit an existing clarification without inference, commit or approval; reload is read-only', async () => {
  const current = { ...fields, id:draftId, project_id:p, version:1, status:'CLARIFY', intent:'clarify',target:null,ambiguities:['Specify the target'] };
  const result = { ...current, ...fields, version:2, status:'DRAFT', ambiguities:[] };
  const requests = [];
  const api = new Buddy('a.b.c',async (url,init) => {
    requests.push([new URL(url),init]); return json(init.method === 'GET' ? current : result);
  });
  const edit = { intent:'review_repository',target:'demo',criteria:['Review the code'] };
  assert.deepEqual(await api.draft(p,draftId),current);
  assert.deepEqual(await api.editDraft(p,current,edit),result);
  assert.deepEqual(requests.map(([,r]) => r.method),['GET','PATCH']);
  for (const [u] of requests) {
    assert.equal(u.pathname,'/api/v1/intent-drafts/' + draftId); assert.equal(u.searchParams.get('project_id'),p);
  }
  assert.deepEqual(JSON.parse(requests[1][1].body),{ ...fields, expected_version:1,ambiguities:[],confidence:null });
  for (const bad of [ {...result,version:1}, {...result,id:goalId}, {...result,project_id:id(7)} ]) {
    await assert.rejects(new Buddy('a.b.c',async () => json(bad)).editDraft(p,current,edit),fail(502));
  }
});

test('clarification, choice, evidence review and decline all write only the question answer and verify the returned receipt', async () => {
  for (const [q, reply, fact] of [
    [question,{kind:'reaffirm'},{response_kind:'answer',answer_ref:'draft:' + draftId}],
    [{...question,kind:'choice',choice_ids:['stay']},{kind:'choice',choice:'stay'},{response_kind:'choice',choice_id:'stay'}],
    [{...question,kind:'evidence_review',choice_ids:['seen']},{kind:'choice',choice:'seen'},{response_kind:'choice',choice_id:'seen'}],
    [question,{kind:'decline'},{response_kind:'decline'}],
  ]) {
    const calls = [];
    const state = reply.kind === 'decline' ? 'DECLINED':'ANSWERED';
    const api = new Buddy('a.b.c',async (url,init) => {
      const u = new URL(url); const path = u.pathname.replace('/api/v1','');
      calls.push([init.method,path]); assert.equal(u.searchParams.get('project_id'),p);
      if (path === '/questions/' + questionId) return json(q);
      if (path === '/goals/' + goalId) return json(goal);
      assert.equal(init.headers['Idempotency-Key'],key);
      assert.deepEqual(JSON.parse(init.body),{schema_version:2,decision_digest:q.decision_digest,expected_version:1,...fact});
      return json({question_id:questionId,answer_id:answerId,state},202);
    });
    assert.equal((await api.answer(p,goal,q,reply,key)).state,state);
    assert.deepEqual(calls,[['GET','/questions/' + questionId],
      ...(reply.kind === 'reaffirm' ? [['GET','/goals/' + goalId]]:[]),['POST','/questions/' + questionId + '/answer']]);
  }
});

test('stale, expired, foreign, or tampered question or committed draft can never dispatch an answer',async () => {
  for (const change of [{goal_id:id(7)}, {version:2}, {decision_digest:'b'.repeat(64)}, {state:'ANSWERED'},
    {kind:'choice',choice_ids:['changed']}, {task_id:'other'}, {question_text_ref:'other'}, {plan_revision:2},
    {expires_at:'2020-01-01T00:00:00Z'}]) {
    const api = new Buddy('a.b.c',async (_,init) => { assert.equal(init.method,'GET'); return json({...question,...change}); });
    await assert.rejects(api.answer(p,goal,question,{kind:'reaffirm'},key),e => fail(409)(e) || fail(502)(e));
  }
  const api = new Buddy('a.b.c',async (url,init) => { assert.equal(init.method,'GET'); return json(url.includes('/goals/') ? {...goal,draft_id:id(7)} : question); });
  await assert.rejects(api.answer(p,goal,question,{kind:'reaffirm'},key),fail(409));
  await assert.rejects(api.answer(p,goal,question,{kind:'choice',choice:'not_offered'},key),fail(409));
  for (const bad of [{question_id:goalId,answer_id:answerId,state:'DECLINED'},
    {question_id:questionId,answer_id:'bad-id',state:'DECLINED'},
    {question_id:questionId,answer_id:answerId,state:'ANSWERED'}]) {
    const api = new Buddy('a.b.c',async (_,init) => init.method === 'POST' ? json(bad,202) : json(question));
    await assert.rejects(api.answer(p,goal,question,{kind:'decline'},key),fail(502));
  }
});
