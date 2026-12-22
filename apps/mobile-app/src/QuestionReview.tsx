import React, { useState } from 'react';
import { Text, View } from 'react-native';
import { openQuestion, type Goal, type Question, type Reply } from './api';
import { Button, Field, StatusTag, humanStatus } from './components';
import { s } from './theme';
import { useExpired } from './use-expired';

export function QuestionReview({ q, goal, busy, onReply, onBack, onRefresh }: {
  q: Question; goal: Goal; busy: boolean; onReply: (goal: Goal, shown: Question, reply: Reply, key: string) => void;
  onBack: () => void; onRefresh: () => void;
}) {
  const [selected, setSelected] = useState<{ goal: Goal; shown: Question; reply: Reply; key: string } | null>(null);
  useExpired(q.expires_at, q.state === 'OPEN');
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
