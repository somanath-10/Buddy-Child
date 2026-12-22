import React, { useState } from 'react';
import { Pressable, Text, TextInput, View, type TextInputProps } from 'react-native';
import type { Goal } from './api';
import type { PageView, Turn } from './pagination';
import { C, s } from './theme';

export function Pager<T>({ view, name, busy, onTurn }: {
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

export function humanStatus(value: string) {
  if (value === 'WAITING_OWNER') return 'Waiting for owner';
  if (value === 'REQUIRES_REVIEW') return 'Needs review';
  const clean = value.toLowerCase().replaceAll('_', ' ');
  return clean.charAt(0).toUpperCase() + clean.slice(1);
}

const reviewStates = new Set([
  'WAITING_OWNER', 'REQUIRES_REVIEW', 'PARTIAL', 'NEEDS_APPROVAL', 'UNKNOWN', 'MANUAL_REVIEW',
  'RECONCILING',
]);

export function DeskTab({ tab, active, disabled, onPress }: {
  tab: string; active: boolean; disabled: boolean; onPress: () => void;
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

export function FocusInput({ multiline, ...props }: TextInputProps) {
  const [focused, setFocused] = useState(false);
  return <TextInput
    {...props} multiline={multiline} placeholderTextColor={C.muted}
    onFocus={() => setFocused(true)} onBlur={() => setFocused(false)}
    style={[s.input, multiline && s.multiline, focused && s.inputFocus]}
  />;
}

export function VoiceSteps() {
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

export function StatusTag({ value }: { value: string }) {
  const confirmed = value === 'COMPLETED' || value === 'SUCCEEDED';
  const review = reviewStates.has(value);
  return <View style={[s.statusTag, confirmed && s.statusConfirmed, review && s.statusReview]}>
    <Text style={[s.statusText, confirmed && s.successText, review && s.warningText]}>
      {humanStatus(value)}
    </Text>
  </View>;
}

export function GoalRow({ goal, disabled, onPress }: {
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

export function EmptyState({ label, helper }: { label: string; helper: string }) {
  return <View style={s.empty}>
    <Text style={s.label}>{label}</Text>
    <Text style={s.muted}>{helper}</Text>
  </View>;
}

export function Heading({ children }: React.PropsWithChildren) {
  return <Text style={s.heading} accessibilityRole="header">{children}</Text>;
}

export function Card({ children }: React.PropsWithChildren) {
  return <View style={s.card}>{children}</View>;
}

export function Field({ name, value }: { name: string; value: string }) {
  return <View style={s.field}><Text style={s.label}>{name}</Text>
    <Text selectable textBreakStrategy="simple" style={s.code}>{value}</Text></View>;
}

export function Button({ label, onPress, disabled, primary, compact, testID, expanded }: {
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
