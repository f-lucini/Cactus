/**
 * Which host profiles a session includes, and the session policy of each
 * (-p PROFILE[=POLICY]).
 *
 * Nothing is listed until asked: one bar searches the host profiles and
 * expands the list (the chevron), whose first row selects everything that
 * matches the search. A glob typed in the same bar (dev-*) is added as a
 * pattern. What is selected stays listed below the bar, each with its policy
 * and a remove button, whatever the search says now.
 */

import { useEffect, useId, useMemo, useRef, useState, type CSSProperties } from 'react';
import type { AwsProfile, ConfigResponse, PolicyOption, PolicySpec } from '../types';
import { Button, DefaultSelect, colors, s } from '../ui';
import { InlinePolicyInput } from './PolicyJsonModal';

export interface ProfileEntry {
  name: string;
  pattern: boolean; // typed in (a glob or a name not in ~/.aws), not picked from the list
  policy: string; // '' = the config's; 'custom' = names/ARNs below; else a managed policy name
  custom: string;
  inlineFile: string;
  // The cactus role's name (-p NAME:ROLE); with ownRole, a role name of the profile's account (-p NAME:ROLE/n;
  // empty: its role_arn).
  role: string;
  // With ownRole, the host profile that assumes that role (-p NAME:ROLE/n@SOURCE; empty: its source_profile).
  source: string;
  ownRole: boolean; // -p NAME/n: the profile's own access, not the cactus role
}

export const CUSTOM = 'custom';

/**
 * Whether an entry, without the Cactus role (every profile's own access, or its /n), ends on its own credentials:
 * a host profile with no role_arn and no role named (SSO). It then has no session policy to choose, managed or
 * inline: the start refuses one.
 */
export function onOwnCredentials(e: ProfileEntry, hostProfiles: AwsProfile[], everyOwn: boolean): boolean {
  if (!(everyOwn || e.ownRole) || e.role.trim()) return false;
  const host = hostProfiles.find((p) => p.name === e.name);
  return host?.role_arn === false; // a glob, or a server that does not say: unknown, the policy stays
}

// The tool's ROLE_NAME_PATTERN and PROFILE_PATTERN.
const ROLE_NAME = /^[A-Za-z0-9][A-Za-z0-9+=,.@_-]{0,63}$/;
const PROFILE_NAME = /^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$/;

/**
 * What the start would refuse, or what would fail at the AssumeRole, in an entry's role and source; null when
 * nothing shows. Read from the form and ~/.aws/config only (no AWS call): whether the role exists and trusts the
 * source is for the AssumeRole to say. Any role assumed takes the session policy; the one kind that cannot be is
 * an IAM Identity Center role (AWSReservedSSO_*), which trusts only the SSO sign-in.
 */
export function roleProblem(e: ProfileEntry, hostProfiles: AwsProfile[], everyOwn: boolean): string | null {
  const role = e.role.trim();
  const own = everyOwn || e.ownRole;
  const source = own ? e.source.trim() : '';
  if (role.startsWith('arn:')) return 'A role name, not an ARN: the account is the profile\'s.';
  if (role && !ROLE_NAME.test(role)) return 'Not a valid IAM role name.';
  if (/^AWSReservedSSO_/.test(role)) {
    return 'An IAM Identity Center role trusts only the SSO sign-in: it cannot be assumed, so it cannot take a session policy. Name a role the source may assume.';
  }
  if (!own) return null;
  if (source && !PROFILE_NAME.test(source)) return 'Not a valid profile name.';
  if (source && hostProfiles.length && !hostProfiles.some((p) => p.name === source)) return `No host profile ${source} in ~/.aws.`;
  const host = hostProfiles.find((p) => p.name === e.name);
  if (host?.role_arn === false) {
    if (source && !role) return 'No role_arn: name the role the source assumes.';
    if (role && !source) return `No source_profile: name the profile that assumes ${role} (it can be ${e.name} itself).`;
  }
  return null;
}

// The tool's NO_ROLE_SUFFIX_PATTERN: `/n[@SOURCE]` taken off the end first, SOURCE without '/'.
const NO_ROLE_SUFFIX = /\/n(?:@([^/]*))?$/;

/** `PROFILE[:ROLE][=POLICY][/n[@SOURCE]]`, the CLI's -p, in its parts. */
export function parsePermission(perm: string): { profile: string; role: string; policy: string; ownRole: boolean; source: string } {
  const suffix = NO_ROLE_SUFFIX.exec(perm);
  const ownRole = suffix !== null;
  const rest = suffix ? perm.slice(0, suffix.index) : perm;
  const eq = rest.indexOf('=');
  const head = eq >= 0 ? rest.slice(0, eq) : rest;
  const colon = head.indexOf(':');
  return {
    profile: colon >= 0 ? head.slice(0, colon) : head,
    role: colon >= 0 ? head.slice(colon + 1) : '',
    policy: eq >= 0 ? rest.slice(eq + 1) : '',
    ownRole,
    source: suffix?.[1] ?? '',
  };
}

const GLOB_CHARS = /[*?[\]!]/;
// Mirrors the tool's PROFILE_GLOB_PATTERN
const GLOB_PATTERN = /^[A-Za-z0-9*?[\]!][A-Za-z0-9._@*?[\]!-]{0,63}$/;

export function globMatch(pattern: string, name: string): boolean {
  const re = '^' + pattern.replace(/[.+^${}()|\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.') + '$';
  try {
    // A pattern of the user's own config, escaped and at most 64 characters.
    // nosemgrep: detect-non-literal-regexp
    return new RegExp(re).test(name);
  } catch {
    return false;
  }
}

function shortPolicyName(ref: string): string {
  return ref.replace(/^arn:aws[a-z-]*:iam::(aws|\d{12}):policy\//, '');
}

function describeSpec(spec: PolicySpec | null): string {
  if (!spec) return 'no policy (fails closed)';
  const managed = spec.managed.map(shortPolicyName).join(', ');
  return managed + (spec.inline ? (managed ? ' + inline' : 'inline file') : '');
}

/** What the config gives this profile when no policy is chosen here. */
export function configPolicyFor(name: string, config: ConfigResponse | null): string {
  if (!config) return 'ReadOnlyAccess';
  for (const rule of config.policies.rules) {
    if (rule.match.some((g) => g === name || globMatch(g, name))) return describeSpec(rule);
  }
  return describeSpec(config.policies.default);
}

export function newEntry(name: string, pattern = false): ProfileEntry {
  return { name, pattern, policy: '', custom: '', inlineFile: '', role: '', source: '', ownRole: false };
}

export function ProfilePicker({
  hostProfiles,
  entries,
  onChange,
  config,
  showAdvanced,
  everyOwn = false,
}: {
  hostProfiles: AwsProfile[];
  entries: ProfileEntry[];
  onChange: (entries: ProfileEntry[]) => void;
  config: ConfigResponse | null;
  showAdvanced: boolean;
  /** Every profile on its own access (-n): an SSO profile then has no session policy. */
  everyOwn?: boolean;
}) {
  // The labels of each profile's role and inline policy point at ids made from it.
  const baseId = useId();
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  const q = query.trim();
  const isGlob = GLOB_CHARS.test(q);
  const matching = useMemo(
    () => hostProfiles.filter((p) => (!q ? true : isGlob ? globMatch(q, p.name) : p.name.toLowerCase().includes(q.toLowerCase()))),
    [hostProfiles, q, isGlob]
  );
  const selectedNames = new Set(entries.map((e) => e.name));
  const allMatchingSelected = matching.length > 0 && matching.every((p) => selectedNames.has(p.name));
  const someMatchingSelected = matching.some((p) => selectedNames.has(p.name));
  const exact = hostProfiles.some((p) => p.name === q);
  const canAddPattern = q.length > 0 && !exact && GLOB_PATTERN.test(q) && !selectedNames.has(q);

  const toggle = (name: string) => {
    if (selectedNames.has(name)) onChange(entries.filter((e) => e.name !== name));
    else onChange([...entries, newEntry(name)]);
  };
  const toggleAll = () => {
    if (allMatchingSelected) onChange(entries.filter((e) => !matching.some((p) => p.name === e.name)));
    else onChange([...entries, ...matching.filter((p) => !selectedNames.has(p.name)).map((p) => newEntry(p.name))]);
  };
  const addPattern = () => {
    if (!canAddPattern) return;
    onChange([...entries, newEntry(q, true)]);
    setQuery('');
  };
  const update = (name: string, patch: Partial<ProfileEntry>) => onChange(entries.map((e) => (e.name === name ? { ...e, ...patch } : e)));

  const policyOptions = config?.defaults.common_policies || [];
  const groups = Array.from(new Set(policyOptions.map((p) => p.group)));

  return (
    <div>
      <div ref={wrap} style={{ position: 'relative' }}>
        <div style={styles.bar}>
          <SearchIcon />
          <input
            style={styles.barInput}
            aria-label="Search the host profiles, or type a glob"
            placeholder={hostProfiles.length ? `Search ${hostProfiles.length} host profiles, or type a glob such as dev-*` : 'Type a profile name or a glob such as dev-*'}
            value={query}
            onChange={(e) => { setQuery(e.target.value); setOpen(true); }}
            onFocus={() => setOpen(true)}
            onKeyDown={(e) => {
              // Escape closes the list, and only the list when the form is in a modal.
              if (e.key === 'Escape' && open) {
                e.preventDefault();
                setOpen(false);
              }
              if (e.key !== 'Enter') return;
              e.preventDefault();
              if (canAddPattern && (isGlob || matching.length === 0)) addPattern();
              else if (matching.length === 1) { toggle(matching[0].name); setQuery(''); }
              else setOpen(true);
            }}
          />
          <button type="button" aria-label={open ? 'Hide the profile list' : 'Show the profile list'} onClick={() => setOpen((v) => !v)} style={styles.chevron}>
            <Chevron up={open} />
          </button>
        </div>

        {open && (
          <div style={styles.dropdown}>
            {matching.length > 0 && (
              <label style={{ ...styles.item, ...styles.itemHead }}>
                <input
                  type="checkbox"
                  checked={allMatchingSelected}
                  ref={(el) => { if (el) el.indeterminate = !allMatchingSelected && someMatchingSelected; }}
                  onChange={toggleAll}
                />
                <span style={{ fontWeight: 600 }}>{q ? `Select all matching "${q}"` : 'Select all'}</span>
                <span style={s.muted}>({matching.length})</span>
              </label>
            )}
            <div style={{ maxHeight: 260, overflow: 'auto' }}>
              {matching.map((p) => (
                <label key={p.name} style={styles.item}>
                  <input type="checkbox" checked={selectedNames.has(p.name)} onChange={() => toggle(p.name)} />
                  <span>{p.name}</span>
                  <span style={s.muted}>{p.region || ''}</span>
                </label>
              ))}
              {matching.length === 0 && !canAddPattern && (
                <div style={{ ...s.empty, padding: 14, fontSize: 13 }}>
                  {hostProfiles.length === 0 ? 'No host profiles found in ~/.aws.' : `No host profile matches "${q}".`}
                </div>
              )}
            </div>
            {canAddPattern && (
              <button type="button" onClick={addPattern} style={{ ...styles.item, ...styles.addRow }}>
                <span style={{ color: colors.primary, fontWeight: 600 }}>+ Add {isGlob ? 'pattern' : 'profile'} <code style={s.mono}>{q}</code></span>
                <span style={s.muted}>
                  {isGlob ? `matches ${matching.length} host profile${matching.length === 1 ? '' : 's'} now; expanded at start` : 'not in ~/.aws'}
                </span>
              </button>
            )}
          </div>
        )}
      </div>

      {entries.length > 0 && (
        <div style={styles.selected}>
          <div style={{ ...s.row, justifyContent: 'space-between', padding: '6px 10px', borderBottom: `1px solid ${colors.border}` }}>
            <span style={{ fontSize: 12, fontWeight: 600, color: colors.muted }}>{entries.length} selected</span>
            <Button small kind="link" onClick={() => onChange([])} title="Deselect every profile" style={{ padding: '0 4px' }}>Clear</Button>
          </div>
          {entries.map((e) => {
            const id = `${baseId}${e.name}`;
            const host = hostProfiles.find((p) => p.name === e.name);
            const own = everyOwn || e.ownRole;
            // No role to assume: no session policy, managed or inline (the start refuses one).
            const direct = onOwnCredentials(e, hostProfiles, everyOwn);
            const problem = roleProblem(e, hostProfiles, everyOwn);
            const directWhy = 'No role_arn and no role named: without the Cactus role this profile hands over its own credentials, '
              + 'which take no session policy. Name a role of its account to have one.';
            return (
              <div key={e.name} style={styles.entry}>
                <div style={styles.entryName}>
                  <span style={{ fontWeight: 600 }}>{e.name}</span>
                  {e.pattern && <span style={styles.patternBadge}>{GLOB_CHARS.test(e.name) ? 'glob' : 'typed'}</span>}
                  <span style={{ ...s.muted, marginLeft: 8 }}>{host?.region || ''}</span>
                </div>
                <div style={{ minWidth: 0 }}>
                  {direct ? (
                    <div style={styles.none} title={directWhy}>No session policy: own credentials</div>
                  ) : <>
                    <DefaultSelect value={e.policy} onChange={(v) => update(e.name, { policy: v })} title={`Session policy for ${e.name} (-p ${e.name}=POLICY)`}
                      configValue={configPolicyFor(e.name, config)}
                      options={[...groups.flatMap((g) => policyOptions.filter((p: PolicyOption) => p.group === g)
                        .map((p) => ({ value: p.value, label: p.label, group: g }))),
                        { value: CUSTOM, label: 'Custom: names or ARNs…' }]} />
                    {e.policy === CUSTOM && (
                      <input
                        style={{ ...s.input, ...s.mono, marginTop: 6 }}
                        aria-label={`Custom policies for ${e.name}`}
                        placeholder="ReadOnlyAccess, arn:aws:iam::123456789012:policy/Mine"
                        value={e.custom}
                        onChange={(ev) => update(e.name, { custom: ev.target.value })}
                      />
                    )}
                  </>}
                </div>
                <button type="button" aria-label={`Remove ${e.name}`} title="Remove from the session" onClick={() => onChange(entries.filter((x) => x.name !== e.name))} style={styles.remove}>
                  ✕
                </button>

                {showAdvanced && <>
                  <div style={{ minWidth: 0 }}>
                    <div style={styles.labelRow}>
                      <label htmlFor={`${id}-role`} style={styles.label}>
                        {own ? 'Role' : 'Cactus role'} <span style={styles.key}>:ROLE</span>
                      </label>
                      {!everyOwn && (
                        <label style={styles.toggle} title="This profile's own access instead of the Cactus role (/n): the role named here, else the one it switches to (role_arn), with the session policy. With neither (SSO) it hands over its own credentials.">
                          <input type="checkbox" checked={e.ownRole} onChange={(ev) => update(e.name, { ownRole: ev.target.checked })} />
                          No Cactus role <span style={styles.key}>/n</span>
                        </label>
                      )}
                    </div>
                    {own ? (
                      <div style={styles.roleRow}>
                        <input id={`${id}-role`} style={{ ...s.input, ...s.mono, ...styles.roleInput }} aria-invalid={problem ? true : undefined}
                          placeholder={host?.role_arn === false ? 'none: own credentials' : 'its role_arn'}
                          title="A role name of this profile's account (not an ARN: the account is the profile's). Empty: the role it switches to (role_arn); with none (SSO), its own credentials."
                          value={e.role} onChange={(ev) => update(e.name, { role: ev.target.value })} />
                        <span style={styles.at} aria-hidden>@</span>
                        <input style={{ ...s.input, ...s.mono, ...styles.roleInput }} aria-label={`Source profile for ${e.name} (optional)`} aria-invalid={problem ? true : undefined}
                          list={`${baseId}-profiles`}
                          placeholder={host?.role_arn === false ? 'source profile' : 'source (optional)'}
                          title="Optional: the host profile that assumes the role (/n@SOURCE). Empty: the profile's source_profile. A profile without one (SSO) needs it to assume a named role: it can be itself."
                          value={e.source} onChange={(ev) => update(e.name, { source: ev.target.value })} />
                      </div>
                    ) : (
                      <input id={`${id}-role`} style={s.input} aria-invalid={problem ? true : undefined} placeholder={config?.role_name || 'CactusAgentRole'}
                        title="The Cactus role to assume in this profile's account instead of the configured one"
                        value={e.role} onChange={(ev) => update(e.name, { role: ev.target.value })} />
                    )}
                    {problem && <div style={styles.problem} role="alert">{problem}</div>}
                  </div>
                  <div style={{ minWidth: 0 }} title={direct ? directWhy : undefined}>
                    <div style={styles.labelRow}>
                      <label htmlFor={`${id}-inline`} style={{ ...styles.label, opacity: direct ? 0.55 : 1 }}>
                        Inline policy <span style={styles.key}>--policy-file</span>
                      </label>
                      {direct && e.inlineFile.trim() && <span style={{ ...s.muted, fontSize: 12 }}>not applied</span>}
                    </div>
                    <InlinePolicyInput id={`${id}-inline`} value={e.inlineFile} onChange={(v) => update(e.name, { inlineFile: v })} title={`Inline policy for ${e.name}`}
                      disabled={direct} />
                  </div>
                  <span />
                </>}
              </div>
            );
          })}
          <datalist id={`${baseId}-profiles`}>
            {hostProfiles.map((p) => <option key={p.name} value={p.name} />)}
          </datalist>
        </div>
      )}
    </div>
  );
}

function SearchIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" style={{ flexShrink: 0, color: colors.muted }}>
      <circle cx="7" cy="7" r="4.5" stroke="currentColor" strokeWidth="1.6" />
      <path d="M10.5 10.5 14 14" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

function Chevron({ up }: { up: boolean }) {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" style={{ transform: up ? 'rotate(180deg)' : undefined, transition: 'transform .15s' }}>
      <path d="M3.5 6 8 10.5 12.5 6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

const styles: Record<string, CSSProperties> = {
  bar: { ...s.input, display: 'flex', alignItems: 'center', gap: 8, padding: '0 6px 0 10px' },
  barInput: { flex: 1, border: 'none', outline: 'none', background: 'transparent', color: colors.text, fontSize: 14, fontFamily: 'inherit', padding: '8px 0', minWidth: 0 },
  chevron: { background: 'none', border: 'none', color: colors.muted, cursor: 'pointer', padding: 6, display: 'flex', borderRadius: 4 },
  dropdown: {
    position: 'absolute',
    left: 0,
    right: 0,
    top: '100%',
    marginTop: 4,
    backgroundColor: colors.surfaceRaised,
    border: `1px solid ${colors.border}`,
    borderRadius: 8,
    boxShadow: '0 8px 24px rgba(0,0,0,0.25)',
    zIndex: 20,
    overflow: 'hidden',
  },
  item: { display: 'flex', alignItems: 'center', gap: 10, padding: '7px 12px', fontSize: 13, cursor: 'pointer', width: '100%', textAlign: 'left', background: 'none', border: 'none', color: colors.text, fontFamily: 'inherit' },
  itemHead: { borderBottom: `1px solid ${colors.border}`, backgroundColor: colors.bg },
  addRow: { borderTop: `1px solid ${colors.border}`, justifyContent: 'space-between' },
  selected: { border: `1px solid ${colors.border}`, borderRadius: 8, marginTop: 8, overflow: 'hidden' },
  // One grid per profile, so the role lines up under the name and the inline policy under the session policy.
  entry: {
    display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1.6fr) auto', columnGap: 12, rowGap: 10,
    alignItems: 'start', padding: '10px 12px', borderBottom: `1px solid ${colors.border}`,
  },
  entryName: { minWidth: 0, padding: '8px 0', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  none: { ...s.input, color: colors.muted, fontSize: 13, opacity: 0.7, cursor: 'not-allowed', borderStyle: 'dashed' },
  labelRow: { display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 8, marginBottom: 5, minHeight: 20 },
  label: { fontSize: 12.5, fontWeight: 600, color: colors.muted },
  key: { fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: 11, fontWeight: 400, color: colors.faint, marginLeft: 4 },
  toggle: { display: 'flex', alignItems: 'center', gap: 5, fontSize: 12.5, color: colors.text, cursor: 'pointer', whiteSpace: 'nowrap' },
  roleRow: { display: 'flex', alignItems: 'center', gap: 4 },
  roleInput: { minWidth: 0, flex: 1 },
  at: { color: colors.faint, fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace' },
  problem: { fontSize: 12, lineHeight: 1.4, color: colors.warning, marginTop: 5 },
  patternBadge: { ...s.badge, marginLeft: 8, backgroundColor: colors.primaryBg, color: colors.primary },
  remove: { background: 'none', border: 'none', color: colors.muted, cursor: 'pointer', fontSize: 13, padding: '8px 6px', lineHeight: 1 },
};
