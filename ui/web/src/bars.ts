/**
 * What each page's context bar holds: the settings of that page changed most
 * often, one place to review them. AWS profiles are not here (they are chosen
 * at each start), nor what is set once (the remote account): those are in the
 * Configure tabs, which do not repeat what a bar holds.
 *
 * A choice in a bar is not saved: the next sessions started from this window
 * get it (startOptions), as the start form's field it has (`start`) or as the
 * `-s KEY=VALUE` items it stands for. "Save as default" writes it to the file.
 * The Configure tabs read the file with the choices laid over it (withChoices),
 * so what they show follows the bars (the agents' models, the Bedrock fields...).
 */

import { agentValue, asRecord, egressWith, fileAgentList, getPath, setPath, settingsBetween, type Data } from './configData';
import { editorHasOwnAi } from './defaults';
import { ON_OFF, pathItem, toBool, toNumber, type BarItem, type BarOption } from './components/ContextBar';
import { ENGINE_LABELS, REMOTE_PERMISSIONS, gitIdentity } from './components/ConfigSections';
import type { Choices } from './configStore';
import type { ConfigResponse, StartSessionOptions } from './types';

/** The item, reaching a new session as the start form's own field. */
function withStart(item: BarItem, start: NonNullable<BarItem['start']>): BarItem {
  return { ...item, start };
}

// The presets, and the value in use when the file sets another one: listed in order, with its unit (pathItem would
// show a bare number).
const withCurrent = (values: number[], current: unknown): number[] => {
  const n = Number(current);
  return [...new Set([...values, ...(current != null && current !== '' && Number.isFinite(n) && n > 0 ? [n] : [])])]
    .sort((a, b) => a - b);
};
const minutes = (values: number[], off = false, current?: unknown): BarOption[] =>
  [...(off ? [{ value: '0', label: 'Off' }] : []), ...withCurrent(values, current).map((m) =>
    ({ value: String(m), label: m < 60 || m % 60 ? `${m} min` : `${m / 60} h` }))];
const hours = (values: number[], current: unknown): BarOption[] =>
  withCurrent(values, current).map((h) => ({ value: String(h), label: `${h} h` }));

/** The agents the file gives (or the editor's default ones), as the agent field does. */
function agentsOf(config: ConfigResponse, data: Data): { agents: string[]; defaults: string[] } {
  const ide = typeof data.ide === 'string' && data.ide ? data.ide : config.ide;
  const defaults = editorHasOwnAi(config.defaults, ide) ? [] : ['claude-code'];
  const named = fileAgentList(data.agent);
  const none = (Array.isArray(data.agent) && data.agent.length === 0) || named.join(',') === 'none';
  return { agents: none ? [] : named.length ? named : config.agents_set ? (config.agents ?? [config.agent]) : defaults, defaults };
}

/** The ways the file's editor can attach (Kiro: SSH only). */
export const ATTACH_LABELS: Record<string, string> = { ssh: 'SSH', 'dev-container': 'Dev Containers' };
// Where a report reads a session's CloudTrail events (logging_account.athena.enabled): the bar's and the start's.
export const CLOUDTRAIL_SOURCES: BarOption[] = [
  { value: 'false', label: 'LookupEvents in each account' }, { value: 'true', label: 'Athena on the organization trail' }];

export function localBar(config: ConfigResponse, data: Data): BarItem[] {
  const d = config.defaults;
  const authMode = String(getPath(data, ['auth', 'mode']) ?? (typeof data.auth === 'string' ? data.auth : config.auth.mode));
  const ide = typeof data.ide === 'string' && data.ide ? data.ide : config.ide;
  const ways = d.ides?.find((i) => i.value === ide)?.attaches?.map((w) => w.value) ?? ['ssh', 'dev-container'];
  return [
    {
      key: 'agent', label: 'Agents', multi: true, value: agentsOf(config, data).agents,
      options: (d.agents || []).map((a) => ({ value: a.value, label: a.label })),
      apply: (file, v) => setPath(file, ['agent'], agentValue(v as string[], agentsOf(config, file).defaults)),
      start: (v) => ({ agent: (v as string[]).length ? v : ['none'] }),
    },
    withStart(pathItem('ide', 'Editor', ['ide'], config.ide, (d.ides || []).map((i) => ({ value: i.value, label: i.label }))),
      (v) => ({ ide: String(v) })),
    withStart(pathItem('attach', 'Attach with', ['attach'], ways.includes(config.attach || 'ssh') ? config.attach || 'ssh' : ways[0],
      ways.map((w) => ({ value: w, label: ATTACH_LABELS[w] ?? w }))), (v) => ({ attach: v as StartSessionOptions['attach'] })),
    {
      key: 'auth', label: 'Sign-in', value: authMode,
      options: [{ value: 'bedrock', label: 'Bedrock' }, { value: 'login', label: 'Native' }],
      apply: (file, v) => setPath(file, ['auth'], { ...(typeof file.auth === 'string' ? {} : asRecord(file.auth)), mode: v }),
    },
  ];
}

// Regions offered for the remote instances (remote.region); one set in the file is listed too. Each needs a network
// there: Set up in that region, or a remote.subnet of it.
export const REMOTE_REGIONS = ['us-east-1', 'us-east-2', 'us-west-2', 'ca-central-1', 'eu-west-1', 'eu-west-2', 'eu-west-3',
  'eu-central-1', 'eu-south-1', 'eu-north-1', 'ap-southeast-1', 'ap-southeast-2', 'ap-northeast-1', 'ap-south-1', 'sa-east-1'];

/** The remote instances' region item: the page bar's, and the start panel's chip of its own. */
export function regionOptions(current: string | null | undefined): BarOption[] {
  return [...new Set([...(current ? [current] : []), ...REMOTE_REGIONS])].map((r) => ({ value: r, label: r }));
}

export function remoteBar(config: ConfigResponse): BarItem[] {
  const r = config.remote;
  if (!r.profile) return [];
  const templates = Object.keys(r.templates ?? {});
  const agentDefault = config.channel.type ? 'ask' : 'edits';
  return [
    ...(templates.length ? [withStart(pathItem('template', 'Template', ['remote', 'template'], r.template ?? '',
      [{ value: '', label: 'None' }, ...templates.map((t) => ({ value: t, label: t }))], (v) => v || undefined),
      (v) => ({ template: String(v) || null }))] : []),
    pathItem('region', 'Instance region', ['remote', 'region'], r.region ?? '',
      [...(r.region ? [] : [{ value: '', label: "remote.profile's" }]), ...regionOptions(r.region)], (v) => v || undefined),
    pathItem('instance', 'Instance type', ['remote', 'instance_type'], r.instance_type,
      ['t3.medium', 't3.large', 't3.xlarge', 'm7i.large', 'm7i.xlarge'].map((t) => ({ value: t, label: t }))),
    pathItem('spot', 'Capacity', ['remote', 'spot'], r.spot, [{ value: 'true', label: 'Spot' }, { value: 'false', label: 'On demand' }], toBool),
    pathItem('idle', 'Stop with no reply', ['remote', 'idle_minutes'], r.idle_minutes,
      minutes([5, 15, 30, 60, 120, 240], false, r.idle_minutes), toNumber),
    pathItem('done', 'Stop when done', ['remote', 'done_minutes'], r.done_minutes,
      minutes([1, 5, 15, 30, 60], false, r.done_minutes), toNumber),
    pathItem('hours', 'Longest run', ['remote', 'max_hours'], r.max_hours, hours([1, 2, 4, 8, 12, 24], r.max_hours), toNumber),
    pathItem('perm', 'The agent may', ['remote', 'agent_permissions'], r.agent_permissions ?? agentDefault, REMOTE_PERMISSIONS),
  ];
}

export function permissionsBar(config: ConfigResponse): BarItem[] {
  const pv = config.policy_validation;
  return [
    withStart(pathItem('ask', 'Permission requests', ['ask_access'], config.ask_access, ON_OFF, toBool),
      (v) => ({ ask_access: v === 'true' })),
    withStart(pathItem('guard', 'Escalation guard', ['escalation_guard'], config.escalation_guard.level,
      config.defaults.escalation_levels.map((l) => ({ value: l, label: l[0].toUpperCase() + l.slice(1) }))),
      (v) => ({ escalation_guard: v as StartSessionOptions['escalation_guard'] })),
    pathItem('validate', 'Access Analyzer', ['policy_validation', 'validate'], pv.validate, ON_OFF, toBool),
    pathItem('fix', 'Offer fixes', ['policy_validation', 'auto_fix'], pv.auto_fix, ON_OFF, toBool),
  ];
}

export function guardrailsBar(config: ConfigResponse): BarItem[] {
  const identity = gitIdentity(undefined, config.git.identity);
  return [
    {
      key: 'egress', label: 'Network', value: config.egress.mode,
      options: [{ value: 'open', label: 'Open' }, { value: 'allowlist', label: 'Allowlist' }],
      apply: (file, v) => setPath(file, ['egress'], egressWith(file, 'mode', v)),
      start: (v) => ({ egress: v as StartSessionOptions['egress'] }),
    },
    {
      key: 'packages', label: 'Package registries', value: String(config.egress.packages), options: ON_OFF,
      apply: (file, v) => setPath(file, ['egress'], egressWith(file, 'packages', v === 'true')),
      start: (v) => ({ egress_packages: v === 'true' }),
    },
    withStart(pathItem('clone', 'Clone mode', ['git', 'clone'], !!config.git.clone, ON_OFF, toBool),
      (v) => ({ git_clone: v === 'true' })),
    withStart(pathItem('identity', 'Git identity', ['git', 'identity'], identity,
      [{ value: 'host', label: 'Yours (host)' }, { value: 'none', label: 'None' },
        ...(identity === 'set' ? [{ value: 'set', label: config.git.name || 'Set' }] : [])]),
      (v) => (v === 'host' || v === 'none' ? { git_identity: v } : {})),
  ];
}

/**
 * The Reports page: the scans and live monitoring. Where CloudTrail events are read and the budget are set
 * once rather than per session, so they are in its Configure tab (and the start form), not here.
 */
export function reportsBar(config: ConfigResponse, data: Data): BarItem[] {
  const a = config.analysis;
  return [
    withStart(pathItem('after', 'Scan after a session', ['analysis', 'auto_minutes'], a.auto_minutes, minutes([5, 15, 30, 60], true), toNumber),
      (v) => ({ report_after: Number(v) })),
    pathItem('level', 'Level', ['analysis', 'level'], a.level,
      config.defaults.analysis_levels.map((l) => ({ value: l, label: l[0].toUpperCase() + l.slice(1) }))),
    pathItem('engine', 'Model', ['analysis', 'engine'], String(getPath(data, ['analysis', 'engine']) ?? ''),
      [{ value: '', label: "The session's agent" },
        ...config.defaults.analysis_engines.map((m) => ({ value: m, label: ENGINE_LABELS[m] }))], (v) => v || undefined),
    withStart(pathItem('every', 'Live checks', ['analysis', 'monitor_minutes'], a.monitor_minutes,
      minutes([5, 15, 30, 60], true), toNumber), (v) => ({ monitor_every: Number(v) })),
    pathItem('notify', 'Notify on danger', ['analysis', 'notify'], a.notify, ON_OFF, toBool),
  ];
}

export function mobileBar(config: ConfigResponse): BarItem[] {
  const c = config.channel;
  if (!c.type) return [];
  return [
    pathItem('notify', "Local sessions' chat", ['channel', 'notify'], c.notify ?? false, ON_OFF, toBool),
    pathItem('replies', "Agent's replies", ['channel', 'agent_replies'], c.agent_replies, ON_OFF, toBool),
    pathItem('commands', 'Commands from the chat', ['channel', 'commands'], c.commands ?? false, ON_OFF, toBool),
    pathItem('voice', 'Voice messages', ['channel', 'voice'], c.voice, ON_OFF, toBool),
  ];
}

/** Every bar by its page, as the file `data` and the config give it. */
function allBars(config: ConfigResponse, data: Data): Record<string, BarItem[]> {
  return {
    sessions: localBar(config, data), remote: remoteBar(config), permissions: permissionsBar(config),
    guardrails: guardrailsBar(config), reports: reportsBar(config, data), mobile: mobileBar(config),
  };
}

/**
 * The file's mapping with the bars' choices written in: what the Configure
 * tabs read the agents, the editor, the sign-in or the network mode from, so
 * they show what the next sessions get. Never saved: the draft stays the file's.
 */
export function withChoices(config: ConfigResponse, data: Data, choices: Choices): Data {
  return Object.entries(allBars(config, data)).reduce((acc, [page, items]) => items.reduce((d, item) => {
    const value = choices[page]?.[item.key];
    return value === undefined ? d : item.apply(d, value);
  }, acc), data);
}

/** The bars whose choices reach a session started from the Web UI: the sessions' own, then the shared ones. */
const SHARED = ['permissions', 'guardrails', 'reports'] as const;

/**
 * What the bars' choices change for a session started here, local or remote:
 * the start form's fields they have, and `-s KEY=VALUE` items for the rest.
 */
export function startOptions(config: ConfigResponse, file: Data, choices: Choices, where: 'local' | 'remote'): Partial<StartSessionOptions> {
  const bars: Record<string, BarItem[]> = {
    sessions: where === 'local' ? localBar(config, file) : [],
    remote: where === 'remote' ? remoteBar(config) : [],
    permissions: permissionsBar(config), guardrails: guardrailsBar(config),
    reports: reportsBar(config, file),
  };
  const options: Partial<StartSessionOptions> = {};
  const settings: string[] = [];
  for (const page of [where === 'local' ? 'sessions' : 'remote', ...SHARED]) {
    for (const item of bars[page]) {
      const value = choices[page]?.[item.key];
      if (value === undefined) continue;
      if (item.start) Object.assign(options, item.start(value));
      else settings.push(...settingsBetween(file, item.apply(file, value)));
    }
  }
  return settings.length ? { ...options, settings } : options;
}

/**
 * A page's start panel: the form's first values (what the bars chose), and
 * the page bar's items that reach a session as `-s` items only, which the
 * form shows as chips of its own (its fields stand for the others).
 */
export function startPanel(config: ConfigResponse, file: Data, choices: Choices, where: 'local' | 'remote'):
  { initial: Partial<StartSessionOptions>; chips: StartChips } {
  const page = where === 'local' ? 'sessions' : 'remote';
  const own = choices[page] ?? {};
  const items = (where === 'local' ? localBar(config, file) : remoteBar(config)).filter((i) => !i.start);
  const keys = new Set(items.map((i) => i.key));
  const rest = Object.fromEntries(Object.entries(own).filter(([k]) => !keys.has(k)));
  const picked = Object.fromEntries(Object.entries(own).filter(([k]) => keys.has(k)));
  return { initial: startOptions(config, file, { ...choices, [page]: rest }, where), chips: { items, file, picked } };
}

/** The chips a start form shows besides its own fields, with the file they change and what the bar chose. */
export interface StartChips {
  items: BarItem[];
  file: Data;
  picked: Record<string, string | string[]>;
}

/** The `-s KEY=VALUE` items the chips' choices stand for. */
export function chipSettings(chips: StartChips, picked: Record<string, string | string[]>): string[] {
  return chips.items.filter((i) => i.key in picked).flatMap((i) => settingsBetween(chips.file, i.apply(chips.file, picked[i.key])));
}
