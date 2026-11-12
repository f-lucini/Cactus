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
  role: string;
  ownRole: boolean; // -p NAME/n: a role of the profile's account, not the cactus role
  source: string; // -p NAME/n@SOURCE: the host profile that assumes it ('' the profile's source_profile)
}

export const CUSTOM = 'custom';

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
  return { name, pattern, policy: '', custom: '', inlineFile: '', role: '', ownRole: false, source: '' };
}

export function ProfilePicker({
  hostProfiles,
  entries,
  onChange,
  config,
  showAdvanced,
}: {
  hostProfiles: AwsProfile[];
  entries: ProfileEntry[];
  onChange: (entries: ProfileEntry[]) => void;
  config: ConfigResponse | null;
  showAdvanced: boolean;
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
          {entries.map((e) => (
            <div key={e.name} style={styles.entry}>
              <div style={styles.entryRow}>
                <div style={{ minWidth: 0, flex: '1 1 160px' }}>
                  <span style={{ fontWeight: 600 }}>{e.name}</span>
                  {e.pattern && <span style={styles.patternBadge}>{GLOB_CHARS.test(e.name) ? 'glob' : 'typed'}</span>}
                  <span style={{ ...s.muted, marginLeft: 8 }}>{hostProfiles.find((p) => p.name === e.name)?.region || ''}</span>
                </div>
                <div style={{ flex: '2 1 260px', minWidth: 0 }}>
                  <DefaultSelect value={e.policy} onChange={(v) => update(e.name, { policy: v })} title="Session policy (-p PROFILE=POLICY)"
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
                </div>
                <button type="button" aria-label={`Remove ${e.name}`} title="Remove from the session" onClick={() => onChange(entries.filter((x) => x.name !== e.name))} style={styles.remove}>
                  ✕
                </button>
              </div>
              {showAdvanced && (
                <div style={styles.entryAdvanced}>
                  <div>
                    <label htmlFor={`${baseId}${e.name}-role`} style={s.label}>IAM role (-p {e.name}:ROLE)</label>
                    <input id={`${baseId}${e.name}-role`} style={s.input} placeholder={e.ownRole ? "the profile's role_arn" : config?.role_name || 'CactusAgentRole'} value={e.role} onChange={(ev) => update(e.name, { role: ev.target.value })} />
                    <label style={{ ...s.row, gap: 6, marginTop: 4, cursor: 'pointer' }} title="No Cactus role for this profile: the IAM role named above, else the role it switches to (role_arn), with the session policy; an SSO profile with no role named hands over its own credentials, with no session policy.">
                      <input type="checkbox" checked={e.ownRole} onChange={(ev) => update(e.name, { ownRole: ev.target.checked, source: '' })} />
                      <span>No Cactus role (<code style={s.mono}>/n</code>)</span>
                    </label>
                    {e.ownRole && (
                      <>
                        <label htmlFor={`${baseId}${e.name}-source`} style={{ ...s.label, marginTop: 6 }}>Assumed from (/n@SOURCE)</label>
                        <input id={`${baseId}${e.name}-source`} style={{ ...s.input, ...s.mono }} placeholder="the profile's source_profile" value={e.source}
                          title="The host profile that assumes the role, the management account's typically."
                          onChange={(ev) => update(e.name, { source: ev.target.value.trim() })} />
                        <div style={s.hint}>
                          For an SSO profile: name a role of its account above (such as OrganizationAccountAccessRole)
                          and the host profile allowed to assume it here. Left empty, an SSO profile hands over its own
                          credentials.
                        </div>
                      </>
                    )}
                  </div>
                  <div>
                    <label htmlFor={`${baseId}${e.name}-inline`} style={s.label}>Inline policy (--policy-file {e.name}=PATH)</label>
                    <InlinePolicyInput id={`${baseId}${e.name}-inline`} value={e.inlineFile} onChange={(v) => update(e.name, { inlineFile: v })} title={`Inline policy for ${e.name}`} />
                  </div>
                </div>
              )}
            </div>
          ))}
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
  entry: { padding: '8px 10px', borderBottom: `1px solid ${colors.border}` },
  entryRow: { display: 'flex', alignItems: 'flex-start', gap: 10, flexWrap: 'wrap' },
  entryAdvanced: { display: 'grid', gridTemplateColumns: '1fr 2fr', gap: 10, marginTop: 8 },
  patternBadge: { ...s.badge, marginLeft: 8, backgroundColor: colors.primaryBg, color: colors.primary },
  remove: { background: 'none', border: 'none', color: colors.muted, cursor: 'pointer', fontSize: 13, padding: '8px 6px', lineHeight: 1 },
};
