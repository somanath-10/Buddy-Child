import { fetch as streamFetch } from 'expo/fetch';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  AccessibilityInfo, ActivityIndicator, Animated, AppState, KeyboardAvoidingView, Platform,
  ScrollView, StatusBar, Text, View,
} from 'react-native';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';
import { actionReviewLabel, ApiError, Buddy, goalCommitIssue, type Action, type Decision, type Draft, type Goal, type GoalCommitOptions, type Notice, type Project, type Question, type Receipt } from './api';
import { ActionReview } from './ActionReview';
import { Button, Card, DeskTab, EmptyState, Field, FocusInput, GoalRow, Heading, Pager, StatusTag, VoiceSteps, humanStatus } from './components';
import { DraftEditor } from './DraftEditor';
import { QuestionReview } from './QuestionReview';
import { C, s } from './theme';
import { emptyPage, readPage, type PageView, type Turn } from './pagination';
import { readSession, removeSession, saveSession } from './auth';
import { DraftAttempt } from './draft-attempt';
import { ForegroundFence, foregroundFailure } from './foreground-fence';
import { canCancel, shouldWatchGoal, watchDelay } from './goal-watch';
import { checkSavedSession, shouldForgetSession } from './restore-session';

const SAMPLE = 'Please review it';
const EDITED_SAMPLE = 'Review my demo repo, do not deploy.';

const STALE = 'Could not refresh from local Buddy.';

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
  const [foreground, setForeground] = useState(AppState.currentState !== 'background');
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

  const readFailed = useCallback((error: unknown, current: boolean) => {
    const failure = foregroundFailure(shouldForgetSession(apiFailure(error), true), current);
    if (failure === 'expire-session') void withOperation(() => caught(error, true));
    else if (failure === 'warn') setProblem(STALE);
  }, [caught, withOperation]);

  useEffect(() => {
    if (!session) return;
    let listening = true;
    const resume = AppState.addEventListener('change', state => {
      setForeground(state === 'active');
      if (state !== 'active' || !listening || lock.current) return;
      const currentRead = foregroundFence.start(scopeVersion);
      if (!currentRead) return;
      const canPublish = () => listening && !lock.current && currentRead();
      // Voice, an open cancellation, and owners with no projects still need an identity check on resume.
      const read = screen === 'Voice' || !project || confirmCancel
        ? session.api.me() : refresh(screen, activeGoal?.id, canPublish);
      void read.catch(error => readFailed(error, canPublish()));
    });
    return () => { listening = false; resume.remove(); };
  }, [activeGoal?.id, confirmCancel, foregroundFence, project, readFailed, refresh, scopeVersion, screen, session]);

  const watchedGoal = shouldWatchGoal({
    foreground, busy, deciding: !!action || !!questionId || confirmCancel,
    status: screen === 'Goals' ? activeGoal?.status : undefined,
  }) ? activeGoal?.id : undefined;
  useEffect(() => {
    if (!watchedGoal) return;
    let watching = true;
    let failures = 0;
    let timer: ReturnType<typeof setTimeout>;
    // Leaving the goal, the foreground or this scope, or opening a decision, ends the watch and its reads.
    async function look() {
      const currentRead = lock.current ? null : foregroundFence.start(scopeVersion);
      const canPublish = () => watching && !lock.current && !!currentRead?.();
      if (currentRead) {
        try {
          await refresh('Goals', watchedGoal, canPublish);
          failures = 0;
          if (canPublish()) setProblem(shown => shown === STALE ? '' : shown);
        } catch (error) {
          failures += 1;
          readFailed(error, canPublish());
        }
      }
      if (watching) timer = setTimeout(() => void look(), watchDelay(failures));
    }
    timer = setTimeout(() => void look(), watchDelay(0));
    return () => { watching = false; clearTimeout(timer); };
  }, [foregroundFence, readFailed, refresh, scopeVersion, watchedGoal]);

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
            {action && <ActionReview action={action} receipt={receipt} confirmed={confirmed} busy={busy}
              onBack={() => { setAction(null); setConfirmed(null); }} onChoose={setConfirmed}
              onConfirm={choice => void run(async () => {
                setConfirmed(null); setAction(null); setReceipt(null);
                const result = await session.api.decide(project.id, action, choice);
                setSucceeded('Server decision: ' + result.state + '. Execution remains separate.');
                await openReview(session.api, project.id, action.action.action_id, action.action.goal_id);
              })}
              onRefresh={() => void run(async () => {
                await openReview(session.api, project.id, action.action.action_id, action.action.goal_id);
              })} />}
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
              {canCancel(activeGoal.status) && (confirmCancel
                ? <><Text style={s.warningText}>Cancellation does not undo external effects.</Text>
                  <Button label="Confirm cancellation" disabled={busy} onPress={() => void run(async () => {
                    setConfirmCancel(false); // A rejected version needs a new read before it is confirmed again.
                    await session.api.cancel(project.id, activeGoal);
                    setSucceeded('Cancellation requested. Watch server state for the result.');
                    await refresh('Goals', activeGoal.id);
                  })} />
                  <Button label="Keep goal running" disabled={busy} onPress={() => setConfirmCancel(false)} /></>
                : <Button label="Request cancellation" disabled={busy} onPress={() => void run(async () => {
                  // The goal moves while it runs. Confirm against its current version, not the one last shown.
                  const latest = await session.api.goal(project.id, activeGoal.id);
                  setActiveGoal(latest);
                  if (canCancel(latest.status)) setConfirmCancel(true);
                  else setSucceeded('This goal can no longer be cancelled. Its current state is shown.');
                })} />)}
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
                  await refresh('Goals', n.goal_id);
                  // Open the exact referenced question, bound to its goal, not whatever the list held.
                  const referenced = await session.api.question(project.id, n.goal_id, n.subject_ref);
                  setQuestions(list => list.some(q => q.question_id === referenced.question_id)
                    ? list.map(q => q.question_id === referenced.question_id ? referenced : q) : [...list, referenced]);
                  setQuestionId(referenced.question_id); setScreen('Goals'); flash();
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
