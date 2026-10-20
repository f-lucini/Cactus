/**
 * What each page's context bar holds: the settings of that page changed most
 * often, one place to review them. AWS profiles are not here (they are chosen
 * at each start), nor what is set once (the attach way, the remote account):
 * those are in the Configure tabs.
 */

import { agentValue, asRecord, egressWith, fileAgentList, getPath, setPath, type Data } from './configData';
import { editorHasOwnAi } from './defaults';
import { ON_OFF, pathItem, toBool, toNumber, type BarItem, type BarOption } from './components/ContextBar';
import { ENGINE_LABELS, REMOTE_PERMISSIONS, gitIdentity } from './components/ConfigSections';
import type { ConfigResponse } from './types';

const minutes = (values: number[], off = false): BarOption[] =>
  [...(off ? [{ value: '0', label: 'Off' }] : []), ...values.map((m) => ({ value: String(m), label: m < 60 || m % 60 ? `${m} min` : `${m / 60} h` }))];

/** The agents the file gives (or the editor's default ones), as the agent field does. */
function agentsOf(config: ConfigResponse, data: Data): { agents: string[]; defaults: string[] } {
  const ide = typeof data.ide === 'string' && data.ide ? data.ide : config.ide;
  const defaults = editorHasOwnAi(config.defaults, ide) ? [] : ['claude-code'];
  const named = fileAgentList(data.agent);
  const none = (Array.isArray(data.agent) && data.agent.length === 0) || named.join(',') === 'none';
  return { agents: none ? [] : named.length ? named : config.agents_set ? (config.agents ?? [config.agent]) : defaults, defaults };
}

export function localBar(config: ConfigResponse, data: Data): BarItem[] {
  const d = config.defaults;
  const authMode = String(getPath(data, ['auth', 'mode']) ?? (typeof data.auth === 'string' ? data.auth : config.auth.mode));
  return [
    {
      key: 'agent', label: 'Agents', multi: true, value: agentsOf(config, data).agents,
      options: (d.agents || []).map((a) => ({ value: a.value, label: a.label })),
      apply: (file, v) => setPath(file, ['agent'], agentValue(v as string[], agentsOf(config, file).defaults)),
    },
    pathItem('ide', 'Editor', ['ide'], config.ide, (d.ides || []).map((i) => ({ value: i.value, label: i.label }))),
    {
      key: 'auth', label: "Agent's sign-in", value: authMode,
      options: [{ value: 'login', label: 'Its own login' }, { value: 'bedrock', label: 'Amazon Bedrock' }],
      apply: (file, v) => setPath(file, ['auth'], { ...(typeof file.auth === 'string' ? {} : asRecord(file.auth)), mode: v }),
    },
  ];
}

export function remoteBar(config: ConfigResponse): BarItem[] {
  const r = config.remote;
  if (!r.profile) return [];
  const templates = Object.keys(r.templates ?? {});
  const agentDefault = config.channel.type ? 'ask' : 'edits';
  return [
    ...(templates.length ? [pathItem('template', 'Template', ['remote', 'template'], r.template ?? '',
      [{ value: '', label: 'None' }, ...templates.map((t) => ({ value: t, label: t }))], (v) => v || undefined)] : []),
    pathItem('instance', 'Instance type', ['remote', 'instance_type'], r.instance_type,
      ['t3.medium', 't3.large', 't3.xlarge', 'm7i.large', 'm7i.xlarge'].map((t) => ({ value: t, label: t }))),
    pathItem('spot', 'Capacity', ['remote', 'spot'], r.spot, [{ value: 'true', label: 'Spot' }, { value: 'false', label: 'On demand' }], toBool),
    pathItem('idle', 'Stop when idle', ['remote', 'idle_minutes'], r.idle_minutes, minutes([15, 30, 60, 120, 240]), toNumber),
    pathItem('hours', 'Longest run', ['remote', 'max_hours'], r.max_hours,
      [2, 4, 8, 12, 24].map((h) => ({ value: String(h), label: `${h} h` })), toNumber),
    pathItem('perm', 'The agent may', ['remote', 'agent_permissions'], r.agent_permissions ?? agentDefault, REMOTE_PERMISSIONS),
  ];
}

export function scheduleBar(config: ConfigResponse): BarItem[] {
  const resume = config.resume;
  return [
    pathItem('local', 'Local sessions at the limit', ['resume', 'local'], resume?.local ?? false,
      [{ value: 'false', label: 'Ask me' }, { value: 'true', label: 'Resume by themselves' }], toBool),
    pathItem('remote', 'Remote sessions at the limit', ['resume', 'remote'], resume?.remote ?? true,
      [{ value: 'false', label: 'Ask me' }, { value: 'true', label: 'Resume by themselves' }], toBool),
    pathItem('perm', 'Unattended, the agent may', ['resume', 'permissions'], resume?.permissions ?? 'edits',
      [{ value: 'edits', label: 'File edits' }, { value: 'all', label: 'Every tool' }]),
  ];
}

export function permissionsBar(config: ConfigResponse): BarItem[] {
  const pv = config.policy_validation;
  return [
    pathItem('ask', 'Permission requests', ['ask_access'], config.ask_access, ON_OFF, toBool),
    pathItem('guard', 'Escalation guard', ['escalation_guard'], config.escalation_guard.level,
      config.defaults.escalation_levels.map((l) => ({ value: l, label: l[0].toUpperCase() + l.slice(1) }))),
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
    },
    {
      key: 'packages', label: 'Package registries', value: String(config.egress.packages), options: ON_OFF,
      apply: (file, v) => setPath(file, ['egress'], egressWith(file, 'packages', v === 'true')),
    },
    pathItem('clone', 'Clone mode', ['git', 'clone'], !!config.git.clone, ON_OFF, toBool),
    pathItem('identity', 'Git identity', ['git', 'identity'], identity,
      [{ value: 'host', label: 'Yours (host)' }, { value: 'none', label: 'None' },
        ...(identity === 'set' ? [{ value: 'set', label: config.git.name || 'Set' }] : [])]),
  ];
}

export function monitoringBar(config: ConfigResponse): BarItem[] {
  const b = config.budget;
  return [
    pathItem('every', 'Live checks', ['analysis', 'monitor_minutes'], config.analysis.monitor_minutes,
      minutes([5, 15, 30, 60], true), toNumber),
    pathItem('notify', 'Notify on danger', ['analysis', 'notify'], config.analysis.notify, ON_OFF, toBool),
    pathItem('tokens', 'Token budget', ['budget', 'agent_tokens'], b.agent_tokens ?? '',
      [{ value: '', label: 'None' }, ...[500_000, 1_000_000, 2_000_000, 5_000_000]
        .map((n) => ({ value: String(n), label: n >= 1_000_000 ? `${n / 1_000_000}M` : `${n / 1000}k` }))], toNumber),
    pathItem('aws', 'AWS budget', ['budget', 'aws_usd'], b.aws_usd ?? '',
      [{ value: '', label: 'None' }, ...[5, 20, 50, 100].map((n) => ({ value: String(n), label: `$${n}` }))], toNumber),
    pathItem('enforce', 'Over budget', ['budget', 'enforce'], b.enforce,
      [{ value: 'false', label: 'Alert me' }, { value: 'true', label: 'Stop and revoke' }], toBool),
  ];
}

export function reportsBar(config: ConfigResponse, data: Data): BarItem[] {
  const a = config.analysis;
  return [
    pathItem('after', 'Scan after a session', ['analysis', 'auto_minutes'], a.auto_minutes, minutes([5, 15, 30, 60], true), toNumber),
    pathItem('level', 'Level', ['analysis', 'level'], a.level,
      config.defaults.analysis_levels.map((l) => ({ value: l, label: l[0].toUpperCase() + l.slice(1) }))),
    pathItem('engine', 'Model', ['analysis', 'engine'], String(getPath(data, ['analysis', 'engine']) ?? ''),
      [{ value: '', label: "The session's agent" },
        ...config.defaults.analysis_engines.map((m) => ({ value: m, label: ENGINE_LABELS[m] }))], (v) => v || undefined),
  ];
}

export function mobileBar(config: ConfigResponse): BarItem[] {
  const c = config.channel;
  if (!c.type) return [];
  return [
    pathItem('notify', 'Notifications', ['channel', 'notify'], c.notify, ON_OFF, toBool),
    pathItem('replies', "Agent's replies", ['channel', 'agent_replies'], c.agent_replies, ON_OFF, toBool),
    pathItem('commands', 'Commands from the chat', ['channel', 'commands'], c.commands ?? false, ON_OFF, toBool),
    pathItem('voice', 'Voice messages', ['channel', 'voice'], c.voice, ON_OFF, toBool),
  ];
}
