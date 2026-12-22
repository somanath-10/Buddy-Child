import React, { useState } from 'react';
import { Text, View } from 'react-native';
import type { Draft, DraftEdit, Intent } from './api';
import { Button, FocusInput, humanStatus } from './components';
import { s } from './theme';

export function DraftEditor({ draft, busy, save, reload, renderCommit }: {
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
