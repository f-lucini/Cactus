/**
 * The escalation-guard level as a slider: off (grey) → low (yellow) →
 * medium (orange) → high (red). Each level is a compact deny set in the guard
 * layer, a layer of its own (2048 characters, shared with the exfiltration
 * guard) apart from the session policy, so no level takes room from the
 * user's statements or from cactus-perm grants.
 *
 * The tick labels sit exactly under the thumb's stops: a range input's thumb
 * travels between the track's ends (minus half a thumb), not between the
 * centres of equal columns.
 */

import { useId, type CSSProperties } from 'react';
import type { EscalationLevel } from '../types';
import { colors } from '../ui';

export const LEVEL_COLORS: Record<EscalationLevel, string> = {
  off: '#8c9891',
  low: '#e8b843',
  medium: '#f97316',
  high: '#ef4444',
};

const DESCRIPTIONS: Record<EscalationLevel, string> = {
  off: 'Only the always-on deny on credentials of another kind (sts:AssumeRo*, AWS Sign-In tokens): the session cannot step out of its scoped credentials.',
  low: 'Also denies minting IAM users, access keys, login profiles, service credentials and API keys, IAM Credential Broker tokens and MFA changes, and stopping or deleting CloudTrail / the GuardDuty detector.',
  medium: 'Also denies iam:PassRole and iam:PassWorkloadIdentityTemplate, creating roles, rewriting policies, trust and boundaries, group membership and reconfiguring CloudTrail: blocks IaC that creates or passes roles.',
  high: 'Also denies running code as an existing role (Lambda, Glue, SSM/ECS exec, CodeBuild, CloudFormation stacks, EC2 user data) and the detection knobs (CloudTrail selectors, Config, Security Hub, GuardDuty filters, EventBridge rules).',
};

const THUMB = 16; // px; the browser's default thumb is about this wide

export function EscalationSlider({
  value,
  onChange,
  levels,
  defaultLevel,
  defaultTag = 'config default',
  disabled = false,
}: {
  value: EscalationLevel | null; // null: the default (the config's, or all profiles' for one profile)
  onChange: (v: EscalationLevel | null) => void;
  levels: EscalationLevel[];
  defaultLevel: EscalationLevel;
  /** Where the default comes from: the config, or (one profile's guard) all profiles' level. */
  defaultTag?: string;
  /** Nothing to set: every profile it would apply to has a level of its own. */
  disabled?: boolean;
}) {
  const id = useId();
  const current = value ?? defaultLevel;
  const index = Math.max(0, levels.indexOf(current));
  const color = LEVEL_COLORS[current];
  const usingDefault = value === null;

  return (
    <fieldset disabled={disabled} style={{ border: 0, margin: 0, padding: 0, minWidth: 0, opacity: disabled ? 0.5 : 1 }}>
      <div style={styles.track}>
        <input
          id={id}
          type="range"
          min={0}
          max={levels.length - 1}
          step={1}
          value={index}
          aria-label="Escalation guard level"
          onChange={(e) => onChange(levels[Number(e.target.value)])}
          style={{ ...styles.range, accentColor: color }}
        />
        <div style={styles.ticks}>
          {levels.map((l, i) => {
            const active = l === current;
            return (
              <button
                key={l}
                type="button"
                onClick={() => onChange(l)}
                style={{
                  ...styles.tick,
                  left: `${(i / Math.max(1, levels.length - 1)) * 100}%`,
                  // The end labels grow inwards, so they stay inside the card.
                  transform: i === 0 ? 'translateX(-6px)' : i === levels.length - 1 ? 'translateX(calc(-100% + 6px))' : 'translateX(-50%)',
                  color: active ? LEVEL_COLORS[l] : colors.faint,
                  fontWeight: active ? 700 : 500,
                }}
              >
                <span style={{ ...styles.dot, backgroundColor: LEVEL_COLORS[l], opacity: i <= index ? 1 : 0.35 }} />
                {l}
              </button>
            );
          })}
        </div>
      </div>
      <div style={{ fontSize: 12, color: colors.muted, marginTop: 4, lineHeight: 1.5 }}>
        <span style={{ color, fontWeight: 600 }}>{current}</span>
        {' — '}
        {DESCRIPTIONS[current]}
        {usingDefault ? (
          <span style={{ color: colors.faint }}> ({defaultTag})</span>
        ) : (
          <button type="button" onClick={() => onChange(null)} style={styles.reset}>
            use the {defaultTag} ({defaultLevel})
          </button>
        )}
      </div>
    </fieldset>
  );
}

const styles: Record<string, CSSProperties> = {
  track: { position: 'relative', padding: `0 0 22px` },
  range: { display: 'block', width: '100%', height: 22, cursor: 'pointer', margin: 0 },
  // The stops are THUMB/2 in from each end of the input, so the label row is inset the same
  ticks: { position: 'absolute', left: THUMB / 2, right: THUMB / 2, top: 24, height: 18 },
  tick: {
    position: 'absolute',
    transform: 'translateX(-50%)',
    background: 'none',
    border: 'none',
    cursor: 'pointer',
    fontSize: 11,
    textTransform: 'uppercase',
    letterSpacing: 0.6,
    display: 'flex',
    alignItems: 'center',
    gap: 5,
    padding: 0,
    whiteSpace: 'nowrap',
    fontFamily: 'inherit',
  },
  dot: { width: 8, height: 8, borderRadius: '50%', display: 'inline-block' },
  reset: { background: 'none', border: 'none', color: colors.primary, cursor: 'pointer', fontSize: 12, padding: '0 0 0 6px', fontFamily: 'inherit' },
};
