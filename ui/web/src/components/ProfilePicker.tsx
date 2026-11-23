/**
 * Which host profiles a session includes, and the session policy of each
 * (-p PROFILE[:ROLE][=POLICY][/n[@SOURCE]]).
 *
 * Nothing is listed until asked: one bar searches the host profiles and
 * expands the list (the chevron), whose first row selects everything that
 * matches the search. A glob typed in the same bar (dev-*) is added as a
 * pattern. What is selected stays listed below the bar, each with its policy
 * and a remove button, whatever the search says now, and "Unrestricted" for no
 * session policy of its own; with "Credentials, ceiling and inline policy per
 * profile", also how its credentials are made (scoped, or a role: a cactus
 * role, or with /n the profile's own, from another profile after @), its
 * ceiling and its inline file. A field that cannot apply (a ceiling on a role,
 * an inline file beside a saved policy, which is one) is shown but disabled.
 *
 * "Apply to all profiles", ticked on one profile, gives every other one the
 * fields filled in on it, and keeps them in step while it stays ticked: on the
 * others those fields are disabled, so no two choices for one profile disagree.
 */

import { useEffect, useId, useMemo, useRef, useState, type CSSProperties } from 'react';
import * as api from '../api';
import type { AwsProfile, ConfigResponse, PolicyOption, PolicySpec, SavedPolicy } from '../types';
import { Button, DefaultSelect, colors, s } from '../ui';
import { InlinePolicyInput, PolicyJsonModal } from './PolicyJsonModal';

/** How a profile's credentials are made: '' the config's; the rest are -p's role forms. */
export type RoleMode = '' | 'none' | 'role' | 'own' | 'source';

export interface ProfileEntry {
  name: string;
  pattern: boolean; // typed in (a glob or a name not in ~/.aws), not picked from the list
  policy: string; // '' = the config's; 'custom' = names/ARNs below; a .json path = a saved policy; else a name
  custom: string;
  inlineFile: string;
  roleMode: RoleMode;
  roleName: string; // with 'role' and 'source'
  source: string; // with 'source': the profile that assumes the role
  ceiling: string; // '' = the config's; 'none' = none; else a policy name, an ARN or a .json file (-s ceiling=)
}

export const CUSTOM = 'custom';
const NEW_POLICY = '__new__';
/** The cactus role template's own default name (templates/cactus-agent-role.yaml): a role chosen with no name and no role_name. */
export const DEFAULT_ROLE_NAME = 'CactusAgentRole';
// The config's IAM role and profile names (config.py ROLE_NAME_PATTERN, PROFILE_PATTERN).
const ROLE_NAME = /^[A-Za-z0-9][A-Za-z0-9+=,.@_-]{0,63}$/;
const SOURCE_NAME = /^[A-Za-z0-9_.@-]{1,64}$/;

/** `PROFILE[:ROLE][=POLICY][/n[@SOURCE]]`, the CLI's -p, in its parts (config.py parse_permission_arg). */
export function parsePermission(perm: string): { profile: string; policy: string; roleMode: RoleMode; roleName: string; source: string } {
  const own = /\/n(@([A-Za-z0-9_.@-]*))?$/.exec(perm);
  const rest = own ? perm.slice(0, own.index) : perm;
  const eq = rest.indexOf('=');
  const head = eq >= 0 ? rest.slice(0, eq) : rest;
  const colon = head.indexOf(':');
  const profile = colon >= 0 ? head.slice(0, colon) : head;
  const roleName = colon >= 0 ? head.slice(colon + 1) : '';
  const source = own?.[2] || '';
  const roleMode: RoleMode = source ? 'source' : own ? 'own' : roleName === 'none' ? 'none' : roleName ? 'role' : '';
  return { profile, policy: eq >= 0 ? rest.slice(eq + 1) : '', roleMode, roleName: roleName === 'none' ? '' : roleName, source };
}

/**
 * One -p value for a profile and one of its policies ('' for none), with its role form. A role chosen with
 * no name is the config's `role_name` (`defaultRole`), else the template's CactusAgentRole, said in the
 * command. `/n` without a source is the profile's own role_arn: no name goes with it.
 */
export function permissionArg(e: ProfileEntry, policy: string, defaultRole?: string | null): string {
  const name = e.roleName.trim() || (e.roleMode === 'role' ? defaultRole?.trim() || DEFAULT_ROLE_NAME : '');
  const role = e.roleMode === 'none' ? ':none'
    : (e.roleMode === 'role' || e.roleMode === 'source') && ROLE_NAME.test(name) ? `:${name}` : '';
  const own = e.roleMode === 'own' || (e.roleMode === 'source' && !SOURCE_NAME.test(e.source.trim())) ? '/n'
    : e.roleMode === 'source' ? `/n@${e.source.trim()}` : '';
  return `${e.name}${role}${policy ? `=${policy}` : ''}${own}`;
}

/** What keeps a profile's credentials from being made as chosen, said before the start; null when nothing. */
export function entryProblem(e: ProfileEntry): string | null {
  const name = e.roleName.trim();
  if ((e.roleMode === 'role' || e.roleMode === 'source') && name && !ROLE_NAME.test(name)) return `${e.name}: ${name} is not an IAM role name.`;
  if (e.roleMode === 'source' && !name) return `${e.name}: name the role of its account that ${e.source.trim()} assumes.`;
  if (e.roleMode === 'source' && !SOURCE_NAME.test(e.source.trim())) return `${e.name}: ${e.source.trim()} is not a profile name.`;
  return null;
}

/** Not narrowed by a session policy of its own (Cactus's `unrestricted`): only the guards apply. */
export const UNRESTRICTED = 'unrestricted';

// How the credentials are made: scoped from yours, or a role (a cactus role; with /n, the profile's own).
const CREDENTIAL_OPTIONS = [
  { value: 'none', label: 'Scoped (your credentials)' },
  { value: 'role', label: 'Role' },
];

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
  if (!config) return 'readonly';
  for (const rule of config.policies.rules) {
    if (rule.match.some((g) => g === name || globMatch(g, name))) return describeSpec(rule);
  }
  return describeSpec(config.policies.default);
}

/** The ceiling the config gives this profile (`ceiling:`, or its mapping's first match), or null for none. */
export function configCeilingFor(name: string, config: ConfigResponse | null): string | null {
  const ceiling = config?.ceiling;
  if (!ceiling || typeof ceiling === 'string') return ceiling || null;
  const match = Object.entries(ceiling).find(([glob]) => glob === name || globMatch(glob, name));
  return match?.[1] || null;
}

/** Whether a profile works as a role (its own choice, else the config's role_name): its ceiling is the role's. */
export function onRole(e: ProfileEntry, config: ConfigResponse | null): boolean {
  return (e.roleMode || (config?.role_name ? 'role' : 'none')) !== 'none';
}

export function newEntry(name: string, pattern = false): ProfileEntry {
  return { name, pattern, policy: '', custom: '', inlineFile: '', roleMode: '', roleName: '', source: '', ceiling: '' };
}

/** The fields filled in on a profile, which "Apply to all profiles" gives the others. */
function filledFields(e: ProfileEntry): Partial<ProfileEntry> {
  return {
    ...(e.policy ? { policy: e.policy, custom: e.custom } : {}),
    ...(e.roleMode ? { roleMode: e.roleMode, roleName: e.roleName, source: e.source } : {}),
    ...(e.ceiling ? { ceiling: e.ceiling } : {}),
    ...(e.inlineFile.trim() ? { inlineFile: e.inlineFile } : {}),
  };
}

/** The basename of a saved policy's path, without .json. */
function policyName(path: string): string {
  return path.split(/[\\/]/).pop()?.replace(/\.json$/, '') || path;
}

export function ProfilePicker({
  hostProfiles,
  entries,
  onChange: setEntries,
  config,
  showAdvanced,
}: {
  hostProfiles: AwsProfile[];
  entries: ProfileEntry[];
  onChange: (entries: ProfileEntry[]) => void;
  config: ConfigResponse | null;
  showAdvanced: boolean;
}) {
  // The label of each profile's inline policy points at an id made from it.
  const baseId = useId();
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  // The profile whose filled fields every other one follows ("Apply to all profiles"), while it is listed.
  const [leaderName, setLeaderName] = useState<string | null>(null);
  const leader = entries.length > 1 ? entries.find((e) => e.name === leaderName) ?? null : null;
  const shared = leader ? filledFields(leader) : {};
  const follow = (list: ProfileEntry[], name: string | null): ProfileEntry[] => {
    const from = list.find((e) => e.name === name);
    return from ? list.map((e) => (e === from ? e : { ...e, ...filledFields(from) })) : list;
  };
  const onChange = (list: ProfileEntry[]) => setEntries(follow(list, leader ? leaderName : null));
  // A field another profile gives this one: shown, not editable here.
  const lockedOn = (e: ProfileEntry, field: keyof ProfileEntry) => Boolean(leader && e.name !== leader.name && field in shared);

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
  // The policies saved from the UI (~/.cactus/policies), listed as session policies of their own.
  const [saved, setSaved] = useState<SavedPolicy[]>([]);
  const [newFor, setNewFor] = useState<string | null>(null);
  useEffect(() => { api.listPolicyFiles().then(setSaved).catch(() => setSaved([])); }, []);
  const choices = (e: ProfileEntry) => {
    const custom = saved.map((p) => ({ value: p.path, label: `${p.name} (custom)`, group: 'Custom, saved' }));
    // A saved policy no longer listed (a restarted session's), still shown as chosen.
    if (e.policy.endsWith('.json') && !saved.some((p) => p.path === e.policy)) {
      custom.push({ value: e.policy, label: `${policyName(e.policy)} (custom)`, group: 'Custom, saved' });
    }
    return [...groups.flatMap((g) => policyOptions.filter((p: PolicyOption) => p.group === g)
      .map((p) => ({ value: p.value, label: p.label, group: g }))),
      ...custom,
      { value: NEW_POLICY, label: 'New custom policy…', group: 'Custom, saved' },
      { value: CUSTOM, label: 'Names or ARNs…', group: 'Other' }];
  };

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
            return (
              <div key={e.name} style={styles.entry}>
                <div style={styles.entryName}>
                  <span style={{ fontWeight: 600 }}>{e.name}</span>
                  {e.pattern && <span style={styles.patternBadge}>{GLOB_CHARS.test(e.name) ? 'glob' : 'typed'}</span>}
                  <span style={{ ...s.muted, marginLeft: 8 }}>{host?.region || ''}</span>
                </div>
                <div style={{ minWidth: 0 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      {e.policy === UNRESTRICTED ? (
                        <div style={styles.unrestricted} title="Cactus's unrestricted: an Allow of everything, narrowed by the guards and by the credentials it comes from">
                          Not narrowed: {onRole(e, config) ? "the role's permissions" : 'your permissions'}, minus the guards
                        </div>
                      ) : (
                        <DefaultSelect value={e.policy} title={lockedOn(e, 'policy') ? `From ${leader?.name}` : `Session policy for ${e.name} (-p ${e.name}=POLICY)`}
                          onChange={(v) => (v === NEW_POLICY ? setNewFor(e.name) : update(e.name, { policy: v }))}
                          disabled={lockedOn(e, 'policy')} configValue={configPolicyFor(e.name, config)} options={choices(e)} />
                      )}
                    </div>
                    <label style={{ ...styles.flagLabel, ...(lockedOn(e, 'policy') ? styles.off : {}) }}
                      title={`No session policy of its own (-p ${e.name}=unrestricted): only the guards narrow it`}>
                      <input type="checkbox" checked={e.policy === UNRESTRICTED} disabled={lockedOn(e, 'policy')}
                        onChange={(ev) => update(e.name, { policy: ev.target.checked ? UNRESTRICTED : '' })} />
                      Unrestricted
                    </label>
                  </div>
                  {e.policy === CUSTOM && (
                    <input
                      style={{ ...s.input, ...s.mono, marginTop: 6 }}
                      aria-label={`Custom policies for ${e.name}`}
                      placeholder="readonly, arn:aws:iam::123456789012:policy/Mine"
                      value={e.custom} disabled={lockedOn(e, 'policy')}
                      onChange={(ev) => update(e.name, { custom: ev.target.value })}
                    />
                  )}
                </div>
                <button type="button" aria-label={`Remove ${e.name}`} title="Remove from the session" onClick={() => onChange(entries.filter((x) => x.name !== e.name))} style={styles.remove}>
                  ✕
                </button>

                {showAdvanced && (() => {
                  // The config's choice for it ('' here) is a role when role_name names one.
                  const kind = onRole(e, config) ? 'role' : 'none';
                  const profileRole = e.roleMode === 'own' || e.roleMode === 'source';
                  const problem = entryProblem(e);
                  const credentialsLocked = lockedOn(e, 'roleMode');
                  const from = leader ? `From ${leader.name} (Apply to all profiles)` : undefined;
                  // A saved policy is an inline policy itself: a second one would replace it (the start refuses it).
                  const savedPolicy = e.policy.endsWith('.json');
                  const configCeiling = configCeilingFor(e.name, config);
                  return (
                    <div style={styles.details}>
                      <div style={{ minWidth: 0, gridColumn: '1 / -1' }}>
                        <div style={styles.labelRow}>
                          <label htmlFor={`${id}-role`} style={styles.label}>
                            Credentials <span style={styles.key}>-p {e.name}:ROLE</span>
                          </label>
                        </div>
                        <div style={styles.credentials}>
                          <DefaultSelect id={`${id}-role`} value={e.roleMode === '' ? '' : kind}
                            onChange={(v) => update(e.name, { roleMode: v as RoleMode })} disabled={credentialsLocked}
                            title={credentialsLocked ? from : `How ${e.name}'s credentials are made`}
                            configValue={config?.role_name ? 'role' : 'none'} style={{ ...s.input, width: 'auto', flex: '0 1 220px' }}
                            options={CREDENTIAL_OPTIONS.map((o) => (o.value === 'role' && config?.role_name ? { ...o, label: `Role ${config.role_name}` } : o))} />
                          {kind === 'role' && <>
                            <input style={{ ...s.input, ...s.mono, flex: '1 1 150px', width: 'auto', minWidth: 0 }} aria-label={`Role name for ${e.name}`}
                              aria-invalid={Boolean(problem)} disabled={e.roleMode === 'own' || credentialsLocked}
                              title={e.roleMode === 'own' ? "The role_arn the profile itself switches to: no name here" : from}
                              placeholder={e.roleMode === 'own' ? "the profile's role_arn" : e.roleMode === 'source' ? 'OrganizationAccountAccessRole'
                                : config?.role_name ? `${config.role_name} (config default)` : `${DEFAULT_ROLE_NAME} (template default)`}
                              value={e.roleMode === 'own' ? '' : e.roleName}
                              onChange={(ev) => update(e.name, { roleName: ev.target.value, roleMode: e.roleMode || 'role' })} />
                            <label style={{ ...styles.flagLabel, ...(credentialsLocked ? styles.off : {}) }}
                              title="Not a cactus role: the role_arn the profile itself switches to (/n), or, with a profile after @, the role named here assumed from that profile">
                              <input type="checkbox" checked={profileRole} disabled={credentialsLocked}
                                onChange={(ev) => update(e.name, { roleMode: ev.target.checked ? (e.source.trim() ? 'source' : 'own') : 'role' })} />
                              Profile role <span style={styles.key}>/n</span>
                            </label>
                            {profileRole && (
                              <input style={{ ...s.input, ...s.mono, flex: '0 1 130px', width: 'auto', minWidth: 0 }} aria-label={`Profile that assumes the role for ${e.name}`}
                                placeholder="@ profile" title="Optional: the profile that assumes the role (/n@PROFILE)" value={e.source}
                                disabled={credentialsLocked}
                                onChange={(ev) => update(e.name, { source: ev.target.value, roleMode: ev.target.value.trim() ? 'source' : 'own' })} />
                            )}
                          </>}
                        </div>
                        {problem && <div style={{ ...s.hint, color: colors.danger }}>{problem}</div>}
                      </div>
                      <div style={{ minWidth: 0 }}>
                        <div style={styles.labelRow}>
                          <label htmlFor={`${id}-ceiling`} style={styles.label}>
                            Ceiling <span style={styles.key}>-s ceiling=</span>
                          </label>
                        </div>
                        <input id={`${id}-ceiling`} style={{ ...s.input, ...s.mono }} list={`${id}-ceilings`}
                          value={kind === 'role' ? '' : e.ceiling} disabled={kind === 'role' || lockedOn(e, 'ceiling')}
                          title={kind === 'role' ? "On a role, the role's own policy is the ceiling" : lockedOn(e, 'ceiling') ? from
                            : 'The most this profile may get, whatever the session policy and the grants: a policy name or ARN, a JSON file, or none'}
                          placeholder={kind === 'role' ? "the role's policy" : `${configCeiling ?? 'none: your permissions'} (config default)`}
                          onChange={(ev) => update(e.name, { ceiling: ev.target.value.trim() })} />
                        <datalist id={`${id}-ceilings`}>
                          {['none', ...policyOptions.filter((p) => p.value !== UNRESTRICTED).map((p) => p.value), ...saved.map((p) => p.path)]
                            .map((v) => <option key={v} value={v} />)}
                        </datalist>
                      </div>
                      <div style={{ minWidth: 0 }}>
                        <div style={styles.labelRow}>
                          <label htmlFor={`${id}-inline`} style={styles.label}>
                            Inline policy <span style={styles.key}>--policy-file</span>
                          </label>
                        </div>
                        <InlinePolicyInput id={`${id}-inline`} value={savedPolicy ? '' : e.inlineFile} onChange={(v) => update(e.name, { inlineFile: v })}
                          disabled={savedPolicy || lockedOn(e, 'inlineFile')}
                          title={savedPolicy ? 'The saved policy chosen is an inline policy itself'
                            : lockedOn(e, 'inlineFile') && from ? from : `Inline policy for ${e.name}`} />
                      </div>
                      {entries.length > 1 && (
                        <label style={{ ...styles.flagLabel, gridColumn: '1 / -1', justifySelf: 'end' }}
                          title="Every other profile gets the fields filled in here (session policy, credentials, ceiling, inline policy) while this stays ticked; the ones left empty stay their own">
                          <input type="checkbox" checked={leader?.name === e.name}
                            onChange={(ev) => {
                              const name = ev.target.checked ? e.name : null;
                              setLeaderName(name);
                              setEntries(follow(entries, name));
                            }} />
                          Apply to all profiles
                        </label>
                      )}
                    </div>
                  );
                })()}
              </div>
            );
          })}
        </div>
      )}
      {newFor && (
        <PolicyJsonModal title={`New custom policy for ${newFor}`} onClose={() => setNewFor(null)}
          onSaved={(path) => {
            update(newFor, { policy: path });
            setNewFor(null);
            api.listPolicyFiles().then(setSaved).catch(() => undefined);
          }} />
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
  // One grid per profile, so the inline policy lines up under the session policy.
  entry: {
    display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1.6fr) auto', columnGap: 12, rowGap: 10,
    alignItems: 'start', padding: '10px 12px', borderBottom: `1px solid ${colors.border}`,
  },
  entryName: { minWidth: 0, padding: '8px 0', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  labelRow: { display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 8, marginBottom: 5, minHeight: 20 },
  label: { fontSize: 12.5, fontWeight: 600, color: colors.muted },
  key: { fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: 11, fontWeight: 400, color: colors.faint, marginLeft: 4 },
  patternBadge: { ...s.badge, marginLeft: 8, backgroundColor: colors.primaryBg, color: colors.primary },
  // A profile's credentials and inline policy, side by side under its name and policy.
  details: { gridColumn: '1 / 3', display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', columnGap: 12, rowGap: 10 },
  flagLabel: { display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: colors.muted, cursor: 'pointer', whiteSpace: 'nowrap' },
  // A flag that cannot change here: greyed.
  off: { opacity: 0.5, cursor: 'not-allowed' },
  // How the credentials are made, the role's name and /n [@ profile]: one line while it fits.
  credentials: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' },
  unrestricted: { ...s.input, display: 'flex', alignItems: 'center', fontSize: 13, color: colors.muted, backgroundColor: colors.bg, minHeight: 36 },
  remove: { background: 'none', border: 'none', color: colors.muted, cursor: 'pointer', fontSize: 13, padding: '8px 6px', lineHeight: 1 },
};
