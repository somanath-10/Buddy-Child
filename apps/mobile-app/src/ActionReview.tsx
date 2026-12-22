import React from 'react';
import { Text, View } from 'react-native';
import { reviewChoices, type Action, type Decision, type Receipt } from './api';
import { Button, Field, humanStatus } from './components';
import { s } from './theme';
import { useExpired } from './use-expired';

export function ActionReview({ action, receipt, confirmed, busy, onBack, onChoose, onConfirm, onRefresh }: {
  action: Action; receipt: Receipt | null; confirmed: Decision | null; busy: boolean; onBack: () => void;
  onChoose: (choice: Decision | null) => void; onConfirm: (choice: Decision) => void; onRefresh: () => void;
}) {
  const expired = useExpired(action.expires_at);
  const choices = reviewChoices(action, receipt);
  return <>
    <Button label="Back to goal" compact disabled={busy} onPress={onBack} />
    <View style={s.warning}>
      <Text style={s.warningHeading}>Protected decision</Text>
      <Text style={s.warningText}>{humanStatus(expired && action.state === 'NEEDS_APPROVAL' ? 'EXPIRED' : action.state)}</Text>
      {expired && ['NEEDS_APPROVAL', 'APPROVED'].includes(action.state) && <Text style={s.warningText} accessibilityLiveRegion="polite">
        This review expired, so no decision can be sent. Refresh to see the current server state.</Text>}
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
      {!receipt && <Text style={s.warningText}>Receipt unavailable. Whether this action ran is not known.</Text>}
    </View>
    {receipt?.receipt_digest && <Field name="Receipt digest" value={receipt.receipt_digest} />}
    {['UNKNOWN', 'RECONCILING', 'MANUAL_REVIEW'].includes(receipt?.state ?? '') &&
      <Text style={s.warningText}>The effect is uncertain. Do not assume completion or retry blindly.</Text>}
    {confirmed ? <>
      <View style={s.warning}><Text style={s.warningText}>Confirm {confirmed} for this exact action only.</Text></View>
      <Button label={'Confirm ' + confirmed} primary disabled={busy || !choices.includes(confirmed)}
        onPress={() => onConfirm(confirmed)} />
      <Button label="Cancel decision" disabled={busy} onPress={() => onChoose(null)} />
    </> : choices.map(choice =>
      <Button label={'Review ' + choice + ' decision'} key={choice} disabled={busy}
        onPress={() => onChoose(choice)} primary={choice === 'approve'} />)}
    <Button label="Refresh action" disabled={busy} onPress={onRefresh} />
  </>;
}
