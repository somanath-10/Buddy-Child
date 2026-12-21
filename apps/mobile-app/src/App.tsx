import { fetch as streamFetch } from 'expo/fetch';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  AccessibilityInfo, ActivityIndicator, Animated, AppState, KeyboardAvoidingView, Platform,
  Pressable, ScrollView, StatusBar, StyleSheet, Text, TextInput, View,
  type TextInputProps,
} from 'react-native';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';
import { Action, actionReviewLabel, ApiError, available, Buddy, Decision, Draft, DraftEdit, Goal, GoalCommitOptions, goalCommitIssue, Intent, Notice, openQuestion, Project, Question, Receipt, Reply } from './api';
import { emptyPage, readPage, type PageView, type Turn } from './pagination';
import { readSession, removeSession, saveSession } from './auth';
import { DraftAttempt } from './draft-attempt';
import { ForegroundFence, foregroundFailure } from './foreground-fence';
import { checkSavedSession, shouldForgetSession } from './restore-session';

const SAMPLE = 'Please review it';
const EDITED_SAMPLE = 'Review my demo repo, do not deploy.';
const TERMINAL = new Set(['COMPLETED', 'FAILED', 'PARTIAL', 'CANCELLED', 'DENIED', 'REQUIRES_REVIEW']);
const C = {
  ink: '#101d35', deep: '#142440', paper: '#f2f6fc', white: '#ffffff', blue: '#204dc1',
  paleBlue: '#e8efff', muted: '#465976', border: '#cbd7e9', amber: '#754609',
  warm: '#fff4dd', green: '#176040', paleGreen: '#e5f5ed',
};

type Screen = 'Voice' | 'Goals' | 'Signals';
type VoiceStage = 'idle' | 'sample' | 'review' | 'type';
type Session = { api: Buddy; projects: PageView<Project> };

function apiFailure(error: unknown) { return error instanceof ApiError ? error : undefined; }

export default function App() {
  return <SafeAreaProvider><StatusBar barStyle="light-content" backgroundColor={C.ink} />
    <SafeAreaView style={s.safe}><Desk /></SafeAreaView>
  </SafeAreaProvider>;
}

function Desk() {
  const [screen, setScreen] = useState<Screen>('Voice');
  const [starting, setStarting] = useState(true);
  const [canRetryRestore, setCanRetryRestore] = useState(false);
  const [session, setSession] = useState<Session | null>(null);
  const [token, setToken] = useState('');
  const [project, setProject] = useState<Project | null>(null);
  const [choosingProject, setChoosingProject] = useState(false);
  const [activeGoal, setActiveGoal] = useState<Goal | null>(null);
  const [goals, setGoals] = useState(emptyPage<Goal>);
  const [questions, setQuestions] = useState<Question[]>([]);
  const [questionId, setQuestionId] = useState<string | null>(null);
  const [actions, setActions] = useState<{ action_id: string; state: string }[]>([]);
  const [notices, setNotices] = useState(emptyPage<Notice>);
  const [action, setAction] = useState<Action | null>(null);
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [confirmed, setConfirmed] = useState<Decision | null>(null);
  const [stage, setStage] = useState<VoiceStage>('idle');
  const [transcript, setTranscript] = useState('');
  const [draftAttempt] = useState(() => new DraftAttempt());
  const [draft, setDraft] = useState<Draft | null>(null);
  const [options, setOptions] = useState<GoalCommitOptions | null>(null);
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const [foregroundFence] = useState(() => new ForegroundFence());
  const [scopeVersion, setScopeVersion] = useState(0);
  const invalidateForeground = useCallback(() => setScopeVersion(foregroundFence.advance()), [foregroundFence]);
  const [problem, setProblem] = useState('');
  const [succeeded, setSucceeded] = useState('');
  const [lastSync, setLastSync] = useState<Date | null>(null);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const animate = useRef(new Animated.Value(1)).current;
  const reduce = useRef(true);
  const [reduceMotion, setReduceMotion] = useState(true);
  const scroll = useRef<ScrollView>(null);

  useEffect(() => { scroll.current?.scrollTo({ y: 0, animated: false }); },
    [screen, activeGoal?.id, action?.action.action_id, questionId, goals.cursor, notices.cursor]);


  useEffect(() => {
    let active = true;
    let observedChange = false;
    function syncMotion(value: boolean) {
      reduce.current = value;
      setReduceMotion(value);
      if (value) {
        animate.stopAnimation();
        animate.setValue(1);
      }
    }
    const change = AccessibilityInfo.addEventListener('reduceMotionChanged', value => {
      observedChange = true;
      syncMotion(value);
    });
    AccessibilityInfo.isReduceMotionEnabled().then(value => {
      if (active && !observedChange) syncMotion(value);
    }).catch(() => {});
    return () => {
      active = false;
      change.remove();
      animate.stopAnimation();
    };
  }, [animate]);

  function flash() {
    if (!reduce.current) {
      animate.stopAnimation();
      animate.setValue(0.87);
      Animated.timing(animate, { toValue: 1, duration: 155, useNativeDriver: true }).start();
    }
  }

  const activate = useCallback((value: Session) => {
    draftAttempt.clear();
    setSession(value);
    setProject(value.projects.items[0] ?? null);
    setToken('');
    setLastSync(new Date());
    setProblem('');
    setCanRetryRestore(false);
  }, [draftAttempt]);

  const start = useCallback(async (bearer: string, remember: boolean) => {
    const api = new Buddy(bearer, streamFetch);
    await api.me();
    const projects = await readPage(emptyPage<Project>(), 'refresh', api.projects, p => p.id);
    if (remember) await saveSession(bearer);
    return { api, projects };
  }, []);

  const resetScope = useCallback(() => {
    draftAttempt.clear();
    invalidateForeground();
    setChoosingProject(false); setProblem('');
    setActiveGoal(null); setGoals(emptyPage()); setNotices(emptyPage()); setActions([]); setQuestions([]); setQuestionId(null);
    setAction(null); setReceipt(null); setConfirmed(null); setConfirmCancel(false);
    setDraft(null); setOptions(null); setStage('idle'); setTranscript(''); setSucceeded('');
  }, [draftAttempt, invalidateForeground]);

  const forget = useCallback(() => {
    setSession(null); setProject(null); setToken(''); setLastSync(null); setScreen('Voice');
    setCanRetryRestore(false);
    resetScope();
    return removeSession();
  }, [resetScope]);

  const caught = useCallback(async (e: unknown, checkedSavedOrActive: boolean) => {
    const message = e instanceof ApiError ? e.message : 'The local request could not be completed.';
    if (shouldForgetSession(apiFailure(e), checkedSavedOrActive)) {
      try { await forget(); }
      catch {
        setProblem(message + ' Buddy could not remove the saved session from this device.');
        return;
      }
    }
    setProblem(message);
  }, [forget]);

  const projectId = project?.id;
  const ownerApi = session?.api;
  const draftStatus = draft?.status;
  useEffect(() => {
    if (!ownerApi || !projectId || draftStatus !== 'DRAFT') return;
    let current = true;
    void ownerApi.goalCommitOptions(projectId).then(result => {
      if (current) setOptions(result);
    }).catch(error => {
      if (current && shouldForgetSession(apiFailure(error), true)) void caught(error, true);
    });
    return () => { current = false; };
  }, [caught, draftStatus, ownerApi, projectId]);

  const blockCommit = draft && options?.project_id === projectId ? options && goalCommitIssue(options, draft) : null;
  const withOperation = useCallback(async (body: () => Promise<void>) => {
    if (lock.current) return;
    lock.current = true; setBusy(true); setProblem(''); setSucceeded('');
    try { await body(); }
    finally { invalidateForeground(); lock.current = false; setBusy(false); }
  }, [invalidateForeground]);

  function run(body: () => Promise<void>, recordSync = true) {
    return withOperation(async () => {
      try { await body(); if (recordSync) setLastSync(new Date()); }
      catch (e) { await caught(e, session !== null); }
    });
  }

  const restore = useCallback(async (isCurrent: () => boolean = () => true) => {
    const result = await checkSavedSession(readSession, bearer => start(bearer, false), apiFailure);
    if (!isCurrent()) return;
    setCanRetryRestore(result.status === 'retry');
    if (result.status === 'ready') activate(result.value);
    else if (result.status === 'expired') await caught(result.error, true);
    else if (result.status === 'retry') {
      setProblem('Could not verify the saved session. Retry or sign in with a current fixture token.');
    }
  }, [activate, caught, start]);

  useEffect(() => {
    let active = true;
    void restore(() => active).finally(() => { if (active) setStarting(false); });
    return () => { active = false; };
  }, [restore]);

  const refresh = useCallback(async (now: Screen, goalId?: string, canPublish: () => boolean = () => true, turn: Turn = 'refresh') => {
    if (!session || !project) return;
    if (now === 'Goals' && goalId) {
      const [item, variants, decisions] = await Promise.all([
        session.api.goal(project.id, goalId), session.api.actions(project.id, goalId), session.api.questions(project.id, goalId),
      ]);
      if (!canPublish()) return;
      setActiveGoal(item); setActions(variants.items); setQuestions(decisions.items);
    } else if (now === 'Goals') {
      const page = await readPage(goals, turn, cursor => session.api.goals(project.id, cursor), g => g.id);
      if (!canPublish()) return;
      setGoals(page);
    } else if (now === 'Signals') {
      const page = await readPage(notices, turn, cursor => session.api.notices(project.id, cursor), n => n.notification_id);
      if (!canPublish()) return;
      setNotices(page);
    }
    setLastSync(new Date());
  }, [session, project, goals, notices]);

  useEffect(() => {
    if (!session) return;
    let listening = true;
    const resume = AppState.addEventListener('change', state => {
      if (state !== 'active' || !listening || lock.current) return;
      const currentRead = foregroundFence.start(scopeVersion);
      if (!currentRead) return;
      const canPublish = () => listening && !lock.current && currentRead();
      // Voice (and owners with no projects) still need an identity check on resume.
      const read = screen === 'Voice' || !project
        ? session.api.me() : refresh(screen, activeGoal?.id, canPublish);
      void read.catch(error => {
        const failure = foregroundFailure(shouldForgetSession(apiFailure(error), true), canPublish());
        if (failure === 'expire-session') void withOperation(() => caught(error, true));
        else if (failure === 'warn') setProblem('Could not refresh from local Buddy.');
      });
    });
    return () => { listening = false; resume.remove(); };
  }, [activeGoal?.id, caught, foregroundFence, project, refresh, scopeVersion, screen, session, withOperation]);

  function navigate(next: Screen) {
    if (lock.current) return;
    invalidateForeground();
    setScreen(next); setAction(null); setReceipt(null); setConfirmed(null); setConfirmCancel(false);
    setActiveGoal(null); setQuestionId(null);
    flash();
    if (next !== 'Voice') void run(() => refresh(next));
  }

  async function openReview(api: Buddy, projectId: string, id: string, goalId: string) {
    setAction(null); setReceipt(null); setConfirmed(null);
    const reviewed = await api.review(projectId, id, goalId);
    setAction(reviewed.action); setReceipt(reviewed.receipt);
  }

  const question = questions.find(q => q.question_id === questionId);
  async function pageProjects(turn: Turn) {
    if (!session) return;
    const page = await readPage(session.projects, turn, session.api.projects, p => p.id);
    setSession({ ...session, projects: page }); // Deliberately keep the selected project.
  }
  function pageList(list: 'Goals' | 'Signals', turn: Turn) {
    return run(() => refresh(list, undefined, undefined, turn));
  }

  function restartVoice() {
    draftAttempt.clear();
    setStage('idle'); setTranscript(''); setDraft(null); setProblem(''); setSucceeded(''); flash();
  }

  if (starting) return <View style={s.initial} accessibilityLiveRegion="polite">
    {reduceMotion ? <View style={s.badgeDot} /> : <ActivityIndicator color={C.white} />}
    <Text style={s.light}>Checking local session</Text>
  </View>;

  return <>
    <View style={s.top}>
      <View style={s.brand}>
        <View style={s.brandTile} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
          <Text style={s.mark}>◈</Text>
        </View>
        <View style={s.brandWordmark}>
          <Text style={s.kicker}>BUDDY OWNER CONSOLE</Text>
          <Text accessibilityRole="header" style={s.brandTitle}>Signal Desk</Text>
        </View>
      </View>
      <View style={s.badge}><View style={s.badgeDot} />
        <Text style={s.badgeText}>LOCAL FIXTURE</Text>
      </View>
    </View>
    {session && <View style={s.tabs} accessibilityRole="tablist">
      {(['Voice', 'Goals', 'Signals'] as const).map(tab =>
        <DeskTab key={tab} tab={tab} active={screen === tab} disabled={busy} onPress={() => navigate(tab)} />
      )}
    </View>}
    <KeyboardAvoidingView style={s.keyboardBody} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
    <ScrollView
      ref={scroll}
      style={s.main}
      contentContainerStyle={s.content}
      keyboardShouldPersistTaps="handled"
      keyboardDismissMode={Platform.OS === 'ios' ? 'interactive' : 'on-drag'}
    >
      <Animated.View style={{ opacity: animate }}>
        {problem ? <View style={s.warning} accessibilityRole="alert" accessibilityLiveRegion="polite">
          <Text style={s.warningText}>{problem}</Text></View> : null}
        {succeeded ? <View style={s.info} accessibilityLiveRegion="polite">
          <Text style={s.infoText}>{succeeded}</Text></View> : null}
        {busy ? <View style={s.row}>
          {reduceMotion ? <View style={s.busyDot} /> : <ActivityIndicator size="small" color={C.blue} />}
          <Text style={s.muted} accessibilityLiveRegion="polite">Waiting for local Buddy…</Text></View> : null}
        {!session ? <Card>
          <Text style={s.overline}>01  /  PRIVATE SESSION</Text>
          <Heading>Open your workspace</Heading>
          <Text style={s.body}>Use a short-lived synthetic token to open your projects. Buddy verifies it before saving it in the device’s secure store.</Text>
          {canRetryRestore && <Button label="Retry saved session" disabled={busy}
            onPress={() => void withOperation(restore)} />}
          <Text style={s.label}>Signed fixture token</Text>
          <FocusInput accessibilityLabel="Fixture session token" testID="fixture-token" value={token}
            onChangeText={setToken} secureTextEntry autoCapitalize="none" autoCorrect={false}
            editable={!busy} selectTextOnFocus maxLength={2048}
            autoComplete="off" importantForAutofill="no" returnKeyType="done"
            placeholder="Paste the local fixture token" />
          <Button label="Open local session" disabled={busy || !token.trim()}
            onPress={() => void run(async () => { activate(await start(token.trim(), true)); })} primary />
        </Card> : <>
          <View style={s.scope}>
            <View style={s.projectTile} accessibilityElementsHidden importantForAccessibility="no-hide-descendants"><Text style={s.projectMark}>▦</Text></View>
            <View style={s.grow}><Text style={s.overline}>CURRENT PROJECT</Text>
              <Text style={s.scopeName}>{project?.name ?? 'No projects available'}</Text></View>
            <Button label="Sign out" onPress={() => void run(forget, false)} disabled={busy} compact />
          </View>
          {(session.projects.items.some(item => item.id !== project?.id) || session.projects.history.length > 0 || !!session.projects.next) &&
            <Button label={choosingProject ? 'Close project list' : 'Switch project'} disabled={busy}
              expanded={choosingProject} compact onPress={() => setChoosingProject(!choosingProject)} />}
          {choosingProject && <View style={s.wrap}>{session.projects.items.map(item =>
            <Button key={item.id} label={item.name} disabled={busy || item.id === project?.id} compact
              onPress={() => {
                if (lock.current) return;
                setProject(item); resetScope(); setScreen('Voice');
              }} />
          )}</View>}
          {choosingProject && <Pager name="projects" view={session.projects} busy={busy} onTurn={turn => void run(() => pageProjects(turn))} />}
          {project && screen === 'Voice' && <Card>
            <View style={s.voiceLead}>
              <Text style={[s.overline, s.voiceOverline]}>01  /  NEW REQUEST</Text>
              <Text style={[s.heading, s.voiceHeading]} accessibilityRole="header">Turn words into a draft</Text>
              <Text style={s.voiceCopy}>Type what you want Buddy to do, or try the voice simulation. Neither starts a goal.</Text>
            </View>
            {stage === 'idle' && <>
              <Button label="Type a request" testID="type-request" disabled={busy}
                onPress={() => { setStage('type'); flash(); }} primary />
              <Button label="Start voice simulation" testID="voice-start" disabled={busy}
                onPress={() => { setStage('sample'); flash(); }} />
            </>}
            {stage === 'sample' && <>
              <VoiceSteps />
              <View style={s.warning}><Text style={s.warningText}>Simulation ready. No microphone, recording, or speech provider is used.</Text></View>
              <Button label="Use simulated transcript" onPress={() => { setTranscript(SAMPLE); setStage('review'); flash(); }} primary disabled={busy} />
              <Button label="Cancel voice simulation" onPress={restartVoice} disabled={busy} />
            </>}
            {(stage === 'review' || stage === 'type') && <>
              <Text style={s.label} accessibilityRole="header">{stage === 'type' ? 'What should Buddy do?' : 'Read-back transcript'}</Text>
              <FocusInput accessibilityLabel={stage === 'type' ? 'Typed request' : 'Read-back transcript'}
                testID={stage === 'type' ? 'typed-request' : 'transcript'} value={transcript}
                placeholder={stage === 'type' ? 'Describe the task, target, and constraints' : undefined}
                onChangeText={text => { draftAttempt.clear(); setTranscript(text); setDraft(null); setProblem(''); setSucceeded(''); }} multiline
                accessibilityHint="Edit these words before preparing a draft. Editing never commits a goal."
                editable={!busy} maxLength={4000} autoCapitalize="sentences" />
              {draft && draft.status === 'CLARIFY' && <View style={s.warning} accessibilityLiveRegion="polite">
                <Text style={s.warningHeading}>Clarification needed</Text>
                <Text style={s.warningText}>{draft.ambiguities.join(' ') || 'Specify the task and target, then prepare it again.'}</Text>
              </View>}
              {stage === 'review' && transcript !== EDITED_SAMPLE && <Button label="Use clearer fixture wording" disabled={busy}
                onPress={() => { draftAttempt.clear(); setTranscript(EDITED_SAMPLE); setDraft(null); setSucceeded(''); }} />}
              <Button label="Prepare draft only" disabled={busy || !transcript.trim()}
                onPress={() => void run(async () => {
                  // One key per deliberate attempt. A lost/pending response never starts a second inference.
                  setDraft(await draftAttempt.send(() => globalThis.expo.uuidv4(),
                    key => session.api.intent(project.id, transcript.trim(), key)));
                  flash();
                })} primary />
              <Button label={stage === 'type' ? 'Discard request' : 'Discard transcript'} onPress={restartVoice} disabled={busy} />
            </>}
            {draft && draft.status !== 'COMMITTED' && <DraftEditor key={draft.id + ':' + draft.version} draft={draft} busy={busy}
              save={fields => void run(async () => {
                const updated = await session.api.editDraft(project.id, draft, fields);
                setDraft(updated); setSucceeded('Draft edits saved. No goal was committed.');
              })} reload={() => void run(async () => { setDraft(await session.api.draft(project.id, draft.id)); })}
              renderCommit={editing => !editing && draft.status === 'DRAFT' && <>
                {blockCommit && <View style={s.warning} accessibilityLiveRegion="polite">
                  <Text style={s.warningText}>{blockCommit} The draft remains editable.</Text>
                  <Button label="Refresh runner options" disabled={busy}
                    onPress={() => void run(async () => { setOptions(await session.api.goalCommitOptions(project.id)); }, false)} compact />
                </View>}
                <Button label="Commit goal explicitly" disabled={busy || !!blockCommit}
                  onPress={() => {
                    if (blockCommit) return;
                    void run(async () => {
                      const result = await session.api.commit(project.id, draft);
                      setDraft(null); setStage('idle'); setTranscript(''); setScreen('Goals');
                      setSucceeded('Goal committed by Buddy.');
                      await refresh('Goals', result.goal_id); flash();
                    });
                  }} primary />
              </>} />}
            {draft && draft.status === 'COMMITTED' && <View style={s.inset} accessibilityLiveRegion="polite">
              <Text style={s.overline}>OWNER REVIEW  /  DRAFT V{draft.version}</Text>
              <Text style={s.detailTitle}>Draft already committed</Text>
              <Text style={s.body}>Intent: {draft.intent} · Target: {draft.target ?? 'None'}</Text>
              <Text style={s.body}>{draft.criteria.join(' · ')}</Text>
              <Text style={s.muted}>This saved draft can no longer be edited.</Text>
            </View>}
            <Text style={s.voiceBoundary}>Preparing a draft never commits a goal or grants an approval.</Text>
          </Card>}
          {project && screen === 'Goals' && <Card>
            <Text style={s.overline}>02  /  AUTHORITATIVE STATE</Text>
            <Heading>{action ? 'Exact action review' : question ? 'Owner question' : activeGoal ? 'Goal detail' : 'Goals'}</Heading>
            {action && <>
              <Button label="Back to goal" compact disabled={busy} onPress={() => { setAction(null); setConfirmed(null); }} />
              <View style={s.warning}>
                <Text style={s.warningHeading}>Protected decision</Text>
                <Text style={s.warningText}>{humanStatus(action.state)}</Text>
              </View>
              <Field name="Operation" value={action.action.payload.operation} />
              {Object.entries(action.action.payload).filter(([k]) => k !== 'operation').map(([k, v]) =>
                <Field key={k} name={k.replaceAll('_', ' ')} value={v} />)}
              <Field name="Exact action hash" value={action.action_hash} />
              <Field name="Scope / project" value={action.action.project_id} />
              <Field name="Policy" value={action.outcome + ' · ' + action.reason + ' · v' + (action.policy_version ?? 'none')} />
              <Field name="Expires" value={action.expires_at} />
              <Text style={s.body}>An approval permits only this exact action. It does not verify execution. A completed external step may not be reversible.</Text>
              <View style={s.receiptBand}>
                  <Text style={s.overline}>EXECUTION RECEIPT</Text>
                <Text style={s.label}>Execution: {receipt?.state ?? 'Not confirmed'}</Text>
              </View>
              {receipt?.receipt_digest && <Field name="Receipt digest" value={receipt.receipt_digest} />}
              {['UNKNOWN', 'RECONCILING', 'MANUAL_REVIEW'].includes(receipt?.state ?? '') &&
                <Text style={s.warningText}>The effect is uncertain. Do not assume completion or retry blindly.</Text>}
              {confirmed ? <>
                <View style={s.warning}><Text style={s.warningText}>Confirm {confirmed} for this exact action only.</Text></View>
                <Button label={'Confirm ' + confirmed} primary disabled={busy || !available(action, confirmed)}
                  onPress={() => void run(async () => {
                    setConfirmed(null); setAction(null); setReceipt(null);
                    const result = await session.api.decide(project.id, action, confirmed);
                    setSucceeded('Server decision: ' + result.state + '. Execution remains separate.');
                    await openReview(session.api, project.id, action.action.action_id, action.action.goal_id);
                  })} />
                <Button label="Cancel decision" disabled={busy} onPress={() => setConfirmed(null)} />
              </> : (['approve', 'decline', 'revoke'] as const).filter(choice => available(action, choice)).map(choice =>
                <Button label={'Review ' + choice + ' decision'} key={choice} disabled={busy}
                  onPress={() => setConfirmed(choice)} primary={choice === 'approve'} />)}
              <Button label="Refresh action" disabled={busy} onPress={() => void run(async () => {
                await openReview(session.api, project.id, action.action.action_id, action.action.goal_id);
              })} />
            </>}
            {activeGoal && !action && question && <QuestionReview key={question.question_id + ':' + question.version}
              q={question} goal={activeGoal} busy={busy} onBack={() => setQuestionId(null)}
              onRefresh={() => void run(() => refresh('Goals', activeGoal.id))}
              onReply={(shownGoal, shownQuestion, reply, key) => void run(async () => {
                const result = await session.api.answer(project.id, shownGoal, shownQuestion, reply, key);
                setSucceeded(result.state === 'ANSWERED' ? 'Answer recorded. No action was approved.' : 'Question declined.');
                await refresh('Goals', activeGoal.id);
              })} />}
            {activeGoal && !action && !question && <>
              <Button label="Back to all goals" disabled={busy} compact onPress={() => {
                setActiveGoal(null); setQuestionId(null); setConfirmCancel(false); void run(() => refresh('Goals'));
              }} />
              <View style={s.goalSummary}>
                <Text style={s.detailTitle}>{activeGoal.target ?? activeGoal.intent}</Text>
                <Text style={s.muted}>Server status: {activeGoal.status}</Text>
                <StatusTag value={activeGoal.status} />
              </View>
              {['PARTIAL', 'REQUIRES_REVIEW'].includes(activeGoal.status) && <View style={s.warning}>
                <Text style={s.warningText}>Some work or effects remain unresolved. Review the exact receipts.</Text>
              </View>}
              <Field name="Goal ID" value={activeGoal.id} />
              <Text style={s.muted}>{activeGoal.criteria.join(' · ')}</Text>
              <Button label="Refresh goal" disabled={busy} onPress={() => void run(() => refresh('Goals', activeGoal.id))} />
              {actions.map((a, index) => <Button key={a.action_id}
                label={actionReviewLabel(a, actions.filter(entry => entry.state === a.state).length, index)} disabled={busy}
                onPress={() => void run(async () => {
                  await openReview(session.api, project.id, a.action_id, activeGoal.id); flash();
                })} />)}
              {!actions.length && <Text style={s.muted}>No protected actions for this goal.</Text>}
              <Text style={s.label}>Owner questions</Text>
              {questions.length === 0 && <Text style={s.muted}>No questions for this goal.</Text>}
              {questions.map(q => <Button key={q.question_id} label={'Review question · ' + humanStatus(q.question_text_ref) + ' · ' + q.state}
                disabled={busy} onPress={() => { setQuestionId(q.question_id); setConfirmCancel(false); flash(); }} />)}
              {!TERMINAL.has(activeGoal.status) && (confirmCancel
                ? <><Text style={s.warningText}>Cancellation does not undo external effects.</Text>
                  <Button label="Confirm cancellation" disabled={busy} onPress={() => void run(async () => {
                    await session.api.cancel(project.id, activeGoal); setConfirmCancel(false);
                    setSucceeded('Cancellation requested. Watch server state for the result.');
                    await refresh('Goals', activeGoal.id);
                  })} />
                  <Button label="Keep goal running" disabled={busy} onPress={() => setConfirmCancel(false)} /></>
                : <Button label="Request cancellation" onPress={() => setConfirmCancel(true)} disabled={busy} />)}
            </>}
            {!activeGoal && !action && <>
              <Text style={s.body}>Statuses come from the authenticated Buddy API.</Text>
              <Button label="Refresh goals" disabled={busy} onPress={() => void run(() => refresh('Goals'))} />
              {goals.loaded && goals.items.length === 0 && <EmptyState label={goals.cursor ? "No goals on this page." : "No goals in this project yet."} helper="When you commit a draft, its server status appears here." />}
              {goals.items.map(g => <GoalRow key={g.id} goal={g}
                disabled={busy} onPress={() => void run(() => refresh('Goals', g.id))} />)}
              <Pager name="goals" view={goals} busy={busy} onTurn={turn => void pageList('Goals', turn)} />
            </>}
          </Card>}
          {project && screen === 'Signals' && <Card>
            <Text style={s.overline}>03  /  OWNER NOTICES</Text>
            <Heading>Signals</Heading>
            <Text style={s.body}>Notices only point to authenticated review. Reading one never answers a question or approves an action.</Text>
            <Button label="Refresh signals" disabled={busy} onPress={() => void run(() => refresh('Signals'))} />
            {notices.loaded && notices.items.length === 0 && <EmptyState label={notices.cursor ? "No notices on this page." : "No in-app notices yet."} helper="Review requests and delivery updates appear here." />}
            {notices.items.map(n => <View key={n.notification_id} style={[s.inset, n.priority === 'P0' && s.warning]}>
              <Text style={s.overline}>{n.priority === 'P0' ? 'PRIORITY REVIEW' : 'DELIVERY UPDATE'} · {n.priority}</Text>
              <Text style={s.detailTitle}>{humanStatus(n.template_id)}</Text>
              <Text style={s.body}>{n.read_at ? 'Read' : 'Unread'} · Goal {humanStatus(n.goal_status)}</Text>
              {n.deliveries.map(d => <Text key={d.channel} style={s.muted}>
                {d.channel}: {d.state} {d.error_code ? '· ' + d.error_code : ''}
              </Text>)}
              <Button label="Open referenced goal" disabled={busy} onPress={() => void run(async () => {
                await refresh('Goals', n.goal_id); setScreen('Goals'); flash();
              })} compact />
              {n.subject_kind === 'action_approval' && <Button label="Review referenced action" disabled={busy}
                onPress={() => void run(async () => {
                  const review = await session.api.reviewNotice(project.id, n);
                  await refresh('Goals', n.goal_id);
                  setQuestionId(null); setConfirmed(null); setConfirmCancel(false);
                  setAction(review.action); setReceipt(review.receipt); setScreen('Goals'); flash();
                })} compact />}
              {n.subject_kind === 'owner_question' && <Button label="Review referenced question" disabled={busy}
                onPress={() => void run(async () => {
                  await refresh('Goals', n.goal_id); setQuestionId(n.subject_ref); setScreen('Goals'); flash();
                })} compact />}
              {!n.read_at && <Button label="Mark notice as read" disabled={busy}
                onPress={() => void run(async () => {
                  await session.api.read(project.id, n.notification_id); await refresh('Signals');
                })} compact />}
            </View>)}
            <Pager name="signals" view={notices} busy={busy} onTurn={turn => void pageList('Signals', turn)} />
          </Card>}
          {lastSync && <Text style={s.footer}>Last verified local response: {lastSync.toLocaleTimeString()}</Text>}
        </>}
      </Animated.View>
    </ScrollView>
    </KeyboardAvoidingView>
  </>;
}

function Pager<T>({ view, name, busy, onTurn }: {
  view: PageView<T>; name: string; busy: boolean; onTurn: (turn: Turn) => void;
}) {
  if (!view.next && !view.history.length) return null;
  return <View style={s.inset}>
    <Text style={s.label} accessibilityLiveRegion="polite">{humanStatus(name)} · Page {view.history.length + 1}</Text>
    <View style={s.wrap}>
      <Button label={'Previous ' + name} disabled={busy || !view.history.length} onPress={() => onTurn('previous')} compact />
      <Button label={'Next ' + name} disabled={busy || !view.next} onPress={() => onTurn('next')} compact />
    </View>
  </View>;
}

function DraftEditor({ draft, busy, save, reload, renderCommit }: {
  draft: Draft; busy: boolean; save: (fields: DraftEdit) => void; reload: () => void;
  renderCommit: (editing: boolean) => React.ReactNode;
}) {
  const [editing, setEditing] = useState(false);
  const [intent, setIntent] = useState(draft.intent);
  const [target, setTarget] = useState(draft.target ?? '');
  const [criteria, setCriteria] = useState(draft.criteria.join('\n'));
  const checks = criteria.split('\n').map(c => c.trim()).filter(Boolean);
  const normalized = intent === 'clarify' ? null : target.trim() || null;
  const changed = intent !== draft.intent || normalized !== draft.target || JSON.stringify(checks) !== JSON.stringify(draft.criteria);
  const valid = (!normalized || /^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$/.test(normalized))
    && checks.length <= 8 && checks.every(c => [...c].length <= 240);
  function edit() {
    setIntent(draft.intent); setTarget(draft.target ?? ''); setCriteria(draft.criteria.join('\n')); setEditing(true);
  }
  return <View style={s.inset}>
    <Text style={s.overline}>OWNER REVIEW  /  DRAFT V{draft.version}</Text>
    <Text style={s.detailTitle}>{draft.status === 'DRAFT' ? 'Draft ready to review' : 'Resolve the saved draft'}</Text>
    <Text style={s.body}>Intent: {humanStatus(draft.intent)} · Target: {draft.target ?? 'None'}</Text>
    {draft.criteria.map((c, i) => <Text key={i} style={s.muted}>• {c}</Text>)}
    <Text style={s.muted}>Deployment is not allowed. Saving edits does not start a goal.</Text>
    {editing ? <>
      <Text style={s.label}>Intent: {humanStatus(intent)}</Text>
      <View style={s.wrap}>{(['review_repository', 'explain', 'clarify'] as const).map((i: Intent) =>
        <Button key={i} label={humanStatus(i)} disabled={busy || i === intent} onPress={() => setIntent(i)} compact />)}</View>
      {intent !== 'clarify' && <>
        <Text style={s.label}>Repository target</Text>
        <FocusInput accessibilityLabel="Repository target" value={target} editable={!busy} autoCapitalize="none" maxLength={80} onChangeText={setTarget} />
      </>}
      <Text style={s.label}>Acceptance criteria (one per line)</Text>
      <FocusInput accessibilityLabel="Acceptance criteria" value={criteria} onChangeText={setCriteria} multiline editable={!busy} maxLength={4000} />
      {!valid && <Text style={s.warningText}>Use a valid target name and up to eight criteria of 240 characters each.</Text>}
      <Button label="Save draft edits" disabled={busy || !valid || !changed} onPress={() => save({ intent, target: normalized, criteria: checks })} primary />
      <Button label="Cancel edits" disabled={busy} onPress={() => setEditing(false)} />
    </> : <Button label="Edit saved draft" disabled={busy} onPress={edit} />}
    <Button label="Reload saved draft" disabled={busy} onPress={reload} />
    {renderCommit(editing)}
  </View>;
}

function QuestionReview({ q, goal, busy, onReply, onBack, onRefresh }: {
  q: Question; goal: Goal; busy: boolean; onReply: (goal: Goal, shown: Question, reply: Reply, key: string) => void;
  onBack: () => void; onRefresh: () => void;
}) {
  const [selected, setSelected] = useState<{ goal: Goal; shown: Question; reply: Reply; key: string } | null>(null);
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (q.state !== 'OPEN') return;
    const remaining = Date.parse(q.expires_at) - now;
    if (remaining <= 0) return;
    const timeout = setTimeout(() => setNow(Date.now()), Math.min(remaining + 1, 2_000_000_000));
    return () => clearTimeout(timeout);
  }, [q.expires_at, q.state, now]);
  const open = openQuestion(q);
  const choose = (reply: Reply) => setSelected({ goal, shown: q, reply, key: 'native-q:' + globalThis.expo.uuidv4() });
  return <View style={s.inset}>
    <Button label="Back to goal" disabled={busy} onPress={onBack} compact />
    <Text style={s.detailTitle}>{humanStatus(q.question_text_ref)}</Text>
    <StatusTag value={!open && q.state === 'OPEN' ? 'EXPIRED' : q.state} />
    <Text style={s.body}>An answer resolves this question within the committed goal. It cannot approve a protected action.</Text>
    <Field name="Decision digest" value={q.decision_digest} /><Field name="Expires" value={q.expires_at} />
    {q.kind === 'clarification' && <Field name="Committed draft" value={goal.draft_id} />}
    {open && (selected ? <>
      <Text style={s.label}>{selected.reply.kind === 'choice' ? humanStatus(selected.reply.choice) :
        selected.reply.kind === 'reaffirm' ? 'Reaffirm the committed draft' : 'Decline this question'}?</Text>
      <Button label="Confirm question response" disabled={busy} primary onPress={() => onReply(selected.goal, selected.shown, selected.reply, selected.key)} />
      <Button label="Change response" disabled={busy} onPress={() => setSelected(null)} />
    </> : <>
      {q.kind === 'clarification' ? <Button label="Reaffirm committed draft" disabled={busy}
        onPress={() => choose({ kind: 'reaffirm' })} /> : q.choice_ids.map(choice =>
          <Button key={choice} label={humanStatus(choice)} disabled={busy} onPress={() => choose({ kind: 'choice', choice })} />)}
      <Button label="Decline question" disabled={busy} onPress={() => choose({ kind: 'decline' })} />
    </>)}
    <Button label="Refresh question" disabled={busy} onPress={onRefresh} />
  </View>;
}

function humanStatus(value: string) {
  if (value === 'WAITING_OWNER') return 'Waiting for owner';
  if (value === 'REQUIRES_REVIEW') return 'Needs review';
  const clean = value.toLowerCase().replaceAll('_', ' ');
  return clean.charAt(0).toUpperCase() + clean.slice(1);
}

const reviewStates = new Set([
  'WAITING_OWNER', 'REQUIRES_REVIEW', 'PARTIAL', 'NEEDS_APPROVAL', 'UNKNOWN', 'MANUAL_REVIEW',
  'RECONCILING',
]);

function DeskTab({ tab, active, disabled, onPress }: {
  tab: Screen; active: boolean; disabled: boolean; onPress: () => void;
}) {
  const [focused, setFocused] = useState(false);
  return <Pressable
    accessibilityRole="tab" accessibilityState={{ selected: active, disabled }}
    accessibilityLabel={tab + ' tab'} testID={'tab-' + tab.toLowerCase()}
    onFocus={() => setFocused(true)} onBlur={() => setFocused(false)}
    disabled={disabled} onPress={onPress}
    style={({ pressed }) => [s.tab, active && s.tabActive, focused && (active ? s.activeTabFocus : s.tabFocus),
      pressed && s.pressed]}
  >
    <Text style={[s.tabText, active && s.tabChosen]}>{tab}</Text>
  </Pressable>;
}

function FocusInput({ multiline, ...props }: TextInputProps) {
  const [focused, setFocused] = useState(false);
  return <TextInput
    {...props} multiline={multiline} placeholderTextColor={C.muted}
    onFocus={() => setFocused(true)} onBlur={() => setFocused(false)}
    style={[s.input, multiline && s.multiline, focused && s.inputFocus]}
  />;
}

function VoiceSteps() {
  const active = 1;
  return <View style={s.steps}>
    {['Simulate', 'Read back', 'Review draft'].map((label, i) =>
      <View key={label} style={[s.step, i === active && s.stepActive]} accessible
        accessibilityLabel={`Step ${i + 1} of 3: ${label}${i === active ? ', next' : ''}`}>
        <Text style={[s.stepNumber, i === active && s.stepActiveText]}>0{i + 1}</Text>
        <Text style={[s.stepLabel, i === active && s.stepActiveText]}>{label}</Text>
      </View>,
    )}
  </View>;
}

function StatusTag({ value }: { value: string }) {
  const confirmed = value === 'COMPLETED' || value === 'SUCCEEDED';
  const review = reviewStates.has(value);
  return <View style={[s.statusTag, confirmed && s.statusConfirmed, review && s.statusReview]}>
    <Text style={[s.statusText, confirmed && s.successText, review && s.warningText]}>
      {humanStatus(value)}
    </Text>
  </View>;
}

function GoalRow({ goal, disabled, onPress }: {
  goal: Goal; disabled: boolean; onPress: () => void;
}) {
  const [focused, setFocused] = useState(false);
  const title = goal.target ?? goal.intent;
  return <Pressable
    accessibilityRole="button" accessibilityLabel={'Open goal · ' + title + ' · ' + goal.status}
    accessibilityHint="Opens the goal and its protected action reviews."
    accessibilityState={{ disabled }} disabled={disabled} onPress={onPress}
    onFocus={() => setFocused(true)} onBlur={() => setFocused(false)}
    style={({ pressed }) => [s.goalRow, disabled && s.disabled, focused && s.focused, pressed && s.pressed]}
  >
    <View style={s.grow}>
      <Text style={s.detailTitle}>{title}</Text>
      <Text style={s.muted}>{humanStatus(goal.intent)}</Text>
      <StatusTag value={goal.status} />
    </View>
    <Text style={s.chevron} accessibilityElementsHidden importantForAccessibility="no">›</Text>
  </Pressable>;
}

function EmptyState({ label, helper }: { label: string; helper: string }) {
  return <View style={s.empty}>
    <Text style={s.label}>{label}</Text>
    <Text style={s.muted}>{helper}</Text>
  </View>;
}

function Heading({ children }: React.PropsWithChildren) {
  return <Text style={s.heading} accessibilityRole="header">{children}</Text>;
}

function Card({ children }: React.PropsWithChildren) {
  return <View style={s.card}>{children}</View>;
}

function Field({ name, value }: { name: string; value: string }) {
  return <View style={s.field}><Text style={s.label}>{name}</Text>
    <Text selectable textBreakStrategy="simple" style={s.code}>{value}</Text></View>;
}

function Button({ label, onPress, disabled, primary, compact, testID, expanded }: {
  label: string; onPress: () => void; disabled?: boolean; primary?: boolean;
  compact?: boolean; testID?: string; expanded?: boolean;
}) {
  const [focused, setFocused] = useState(false);
  return <Pressable accessibilityRole="button" accessibilityLabel={label} accessibilityState={{ disabled: !!disabled, expanded }}
    onPress={onPress} disabled={disabled} testID={testID}
    onFocus={() => setFocused(true)} onBlur={() => setFocused(false)}
    style={({ pressed }) => [s.button, primary && s.primary, compact && s.compact,
      disabled && s.disabled, focused && (primary ? s.primaryFocus : s.focused), pressed && s.pressed]}>
    <Text style={[s.buttonText, primary && s.light, disabled && s.disabledText]}>{label}</Text>
  </Pressable>;
}

const s = StyleSheet.create({
  safe: { flex: 1, backgroundColor: C.ink },
  initial: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 12 },
  top: {
    backgroundColor: C.ink, paddingHorizontal: 18, paddingVertical: 14,
    flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: 10,
  },
  brand: { flexDirection: 'row', gap: 10, alignItems: 'center', flexShrink: 1 },
  brandTile: {
    width: 38, height: 38, borderRadius: 12, backgroundColor: '#243c64',
    alignItems: 'center', justifyContent: 'center', borderWidth: 1, borderColor: '#47618f',
  },
  mark: { color: '#c7d9ff', fontSize: 27, lineHeight: 30 },
  brandWordmark: { flexShrink: 1 },
  kicker: { color: '#bed0f5', fontSize: 9, letterSpacing: 1.05, fontWeight: '800' },
  brandTitle: { color: C.white, fontSize: 25, fontWeight: '800', letterSpacing: -0.6 },
  badge: {
    flexDirection: 'row', alignItems: 'center', gap: 5, backgroundColor: '#253b60',
    borderColor: '#405985', borderWidth: 1, borderRadius: 7, paddingHorizontal: 7, paddingVertical: 5,
  },
  badgeDot: { height: 5, width: 5, borderRadius: 3, backgroundColor: '#a9c3ff' },
  badgeText: { color: '#e4ecff', fontSize: 9, letterSpacing: 0.4, fontWeight: '800' },
  tabs: { flexDirection: 'row', gap: 7, paddingHorizontal: 16, paddingBottom: 12 },
  tab: {
    flex: 1, minHeight: 48, paddingHorizontal: 4, alignItems: 'center', justifyContent: 'center',
    borderRadius: 10, borderWidth: 2, borderColor: 'transparent',
  },
  tabActive: { backgroundColor: '#dce8ff' },
  tabFocus: { borderColor: '#a8bdff' },
  activeTabFocus: { borderColor: '#20408e' },
  tabText: { color: '#e0eaff', fontWeight: '700', fontSize: 15, textAlign: 'center' },
  tabChosen: { color: C.ink },
  keyboardBody: { flex: 1, backgroundColor: C.paper },
  main: { flex: 1, backgroundColor: C.paper },
  content: { padding: 16, paddingBottom: 30, width: '100%', maxWidth: 650, alignSelf: 'center' },
  scope: {
    flexDirection: 'row', alignItems: 'center', gap: 10, marginBottom: 13,
    backgroundColor: '#e7edf8', borderRadius: 12, padding: 8, paddingLeft: 10,
  },
  projectTile: {
    width: 31, height: 31, borderRadius: 8, backgroundColor: C.white,
    alignItems: 'center', justifyContent: 'center',
  },
  projectMark: { color: C.blue, fontSize: 18, fontWeight: '800' },
  scopeName: { color: C.ink, fontWeight: '800', fontSize: 16, marginTop: 1 },
  grow: { flex: 1 },
  wrap: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginBottom: 12 },
  card: {
    backgroundColor: C.white, borderColor: C.border, borderWidth: 1, borderRadius: 16,
    padding: 14, gap: 10,
  },
  voiceLead: { backgroundColor: C.deep, borderRadius: 12, padding: 12, gap: 5 },
  voiceHeading: { color: C.white },
  voiceOverline: { color: '#b8cdf6' },
  voiceCopy: { color: '#e3edff', fontSize: 14, lineHeight: 19 },
  voiceBoundary: {
    color: C.muted, backgroundColor: '#f4f7fc', padding: 10, borderRadius: 8, fontSize: 13, lineHeight: 18,
  },
  steps: { flexDirection: 'row', flexWrap: 'wrap', gap: 6 },
  step: {
    flex: 1, minWidth: 89, paddingVertical: 7, paddingHorizontal: 8, gap: 2,
    borderColor: '#d8e1f0', borderWidth: 1, borderRadius: 9, backgroundColor: '#f7faff',
  },
  stepActive: { borderColor: '#9fb7f0', backgroundColor: C.paleBlue },
  stepNumber: { color: C.muted, fontSize: 10, fontWeight: '800', letterSpacing: 1.1 },
  stepLabel: { color: C.ink, fontSize: 12, fontWeight: '700' },
  stepActiveText: { color: '#20408e' },
  inset: { backgroundColor: '#f7faff', padding: 12, borderRadius: 10, gap: 9, borderWidth: 1, borderColor: C.border },
  heading: { color: C.ink, fontSize: 26, fontWeight: '800', letterSpacing: -0.55 },
  detailTitle: { color: C.ink, fontSize: 17, fontWeight: '800', letterSpacing: -0.22 },
  overline: { color: C.muted, fontSize: 10, fontWeight: '800', letterSpacing: 1.15 },
  body: { color: C.ink, fontSize: 15, lineHeight: 21 },
  muted: { color: C.muted, fontSize: 13, lineHeight: 19 },
  light: { color: C.white },
  label: { color: C.ink, fontWeight: '800', fontSize: 14 },
  code: { color: C.ink, fontSize: 13, lineHeight: 19, fontFamily: 'monospace' },
  field: {
    backgroundColor: '#f5f8fe', borderColor: '#d8e2f0', borderWidth: 1,
    borderRadius: 8, gap: 3, padding: 9,
  },
  input: {
    color: C.ink, paddingHorizontal: 12, paddingVertical: 9, fontSize: 15, borderWidth: 2,
    borderColor: '#8ca0bc', borderRadius: 9, minHeight: 49, backgroundColor: '#fbfdff',
  },
  inputFocus: { borderColor: C.blue, backgroundColor: C.white },
  multiline: { minHeight: 76, textAlignVertical: 'top' },
  row: { flexDirection: 'row', alignItems: 'center', gap: 8, paddingVertical: 6 },
  warning: {
    padding: 10, backgroundColor: C.warm, borderColor: '#eac88f', borderWidth: 1, borderRadius: 9,
    marginBottom: 3, gap: 4,
  },
  warningHeading: { color: C.amber, fontWeight: '800', fontSize: 16 },
  warningText: { color: C.amber, fontWeight: '700', fontSize: 13, lineHeight: 18 },
  info: { padding: 10, backgroundColor: C.paleBlue, borderRadius: 9, marginBottom: 4 },
  infoText: { color: '#20408e', fontWeight: '700', fontSize: 13, lineHeight: 18 },
  busyDot: { width: 7, height: 7, borderRadius: 4, backgroundColor: C.blue },
  successText: { color: C.green, fontWeight: '700', fontSize: 13, lineHeight: 18 },
  goalSummary: { backgroundColor: '#edf3fc', borderRadius: 9, gap: 5, padding: 11 },
  goalRow: {
    flexDirection: 'row', minHeight: 76, alignItems: 'center', gap: 9, backgroundColor: '#f8faff',
    borderColor: C.border, borderWidth: 2, borderRadius: 10, padding: 10,
  },
  statusTag: {
    alignSelf: 'flex-start', backgroundColor: C.paleBlue, borderRadius: 6,
    paddingHorizontal: 6, paddingVertical: 3, marginTop: 4,
  },
  statusConfirmed: { backgroundColor: C.paleGreen },
  statusReview: { backgroundColor: C.warm },
  statusText: { color: '#20408e', fontWeight: '800', fontSize: 11 },
  chevron: { color: C.blue, fontSize: 27, lineHeight: 30 },
  receiptBand: {
    gap: 4, padding: 10, borderLeftWidth: 3, borderLeftColor: '#9bb1d8', backgroundColor: '#edf3fc',
    borderRadius: 8,
  },
  empty: { backgroundColor: '#f4f7fc', borderRadius: 9, gap: 4, padding: 11 },
  footer: { color: C.muted, fontSize: 12, marginTop: 12 },
  button: {
    minHeight: 48, paddingVertical: 9, paddingHorizontal: 11, borderWidth: 2,
    borderColor: '#9badc7', borderRadius: 9, alignItems: 'center', justifyContent: 'center',
  },
  primary: { backgroundColor: C.blue, borderColor: C.blue },
  compact: { alignSelf: 'flex-start' },
  buttonText: { color: C.ink, fontSize: 14, fontWeight: '800', textAlign: 'center' },
  disabled: { backgroundColor: '#e8edf7', borderColor: '#c4cfe2' },
  disabledText: { color: '#4b5f7e' },
  focused: { borderColor: '#244894', backgroundColor: '#e9f0ff' },
  primaryFocus: { borderColor: '#9bb5ff', backgroundColor: C.ink },
  pressed: { opacity: 0.8 },
});
