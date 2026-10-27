/**
 * The `cactus start` command line equivalent to a set of start options: shown
 * under Advanced in the session form and next to "Start again" on a finished
 * session (whose options are the record the backend kept in meta.json).
 */

import type { StartSessionOptions } from './types';

export function shellQuote(value: string): string {
  return /^[A-Za-z0-9_./:=@,-]+$/.test(value) ? value : `'${value.replace(/'/g, "'\\''")}'`;
}

/** The options in the order `cactus start -h` lists them; the KEY=VALUE ones as src/cli.py reads them. */
export function cliCommand(options: Partial<StartSessionOptions>, createWorkspace = false): string {
  const parts = ['cactus start'];
  const group = (flag: string, items: string[]) => {
    const given = items.filter(Boolean);
    if (given.length) parts.push(flag, shellQuote(given.join(',')));
  };
  if (options.no_aws) parts.push('-p', 'none');
  else for (const p of options.permissions || []) parts.push('-p', shellQuote(p));
  for (const r of options.roles || []) parts.push('-r', shellQuote(r));
  // true: every profile's own role (-n); 'direct': every profile's own credentials (-n direct).
  const noRole = options.no_role as boolean | 'direct' | null | undefined;
  if (noRole === 'direct') parts.push('-n', 'direct');
  else if (noRole) parts.push('-n');
  if (options.ask_access != null) parts.push('-a', String(options.ask_access));
  if (options.escalation_guard) parts.push('-g', options.escalation_guard);
  // A -s item of a section with an option of its own is shown as that option's item, as src/cli.py reads it.
  const settings = settingItems(options);
  const inSection = (flag: string) => settings.flatMap((s) => (sectionItem(s)?.[0] === flag ? [sectionItem(s)![1]] : []));
  group('-b', [item('tokens', options.token_budget), item('aws', options.aws_budget), ...inSection('-b')]);
  group('-w', [...prefixed('tool', options.tools), ...prefixed('ext', options.extensions)]);
  for (const s of settings.filter((x) => !sectionItem(x))) parts.push('-s', shellQuote(s));
  if (options.config_path) parts.push('-c', shellQuote(options.config_path));
  if (createWorkspace) parts.push('-y');
  const agents = agentList(options.agent);
  if (agents.length) parts.push('--agent', agents.join(','));
  // A remote session opens no editor; a local one without it: --ide none.
  const noEditor = !options.remote && options.launch_ide === false;
  group('--ide', [noEditor ? 'none' : options.ide || '', item('attach', options.attach)]);
  group('--egress', [options.egress || '', ...prefixed('allow', options.egress_allow), ...prefixed('deny', options.egress_deny),
                     ...prefixed('undeny', options.egress_undeny), item('packages', options.egress_packages),
                     item('exfiltration', options.exfiltration_guard), ...inSection('--egress')]);
  group('--git', [...gitItems(options), ...inSection('--git')]);
  group('--scan', [item('after', options.report_after), item('every', options.monitor_every), ...inSection('--scan')]);
  for (const f of options.policy_files || []) parts.push('--policy-file', shellQuote(f));
  if (options.region) parts.push('--region', options.region);
  // '' is the main config alone, which `--org ''` asks for even when Settings selects an organization.
  if (options.org != null) parts.push('--org', shellQuote(options.org));
  if (options.remote) {
    parts.push('--remote');
    if (options.continue_session) parts.push('--continue');
    if (options.task || !options.template) parts.push('--task', options.task ? shellQuote(options.task) : "'<task>'");
    if (options.template) parts.push('--template', shellQuote(options.template));
    if (options.new_folder) parts.push('--new-folder');
  }
  // A new folder by its name alone: the CLI makes it under remote.folders.
  parts.push(options.new_folder ? shellQuote(options.new_folder) : options.workspace ? shellQuote(options.workspace) : '<workspace>');
  return parts.join(' ');
}

function item(key: string, value: unknown): string {
  return value == null ? '' : `${key}=${value}`;
}

function prefixed(key: string, values?: string[]): string[] {
  return (values || []).map((v) => `${key}=${v}`);
}

// Display names; the server's config route has the full records (defaults.agents, defaults.ides).
const AGENT_NAMES: Record<string, string> = { 'claude-code': 'Claude Code', codex: 'Codex' };
const EDITOR_NAMES: Record<string, string> = { vscode: 'VS Code', cursor: 'Cursor', kiro: 'Kiro' };

/** "Claude Code + Codex in VS Code": what a session ran, or '' when the server did not say. */
export function agentsAndEditor(agents?: string[] | null, ide?: string | null): string {
  // No agent: the editor's own AI.
  if (!agents?.length) return ide ? `${EDITOR_NAMES[ide] || ide}'s own AI` : '';
  const names = agents.map((a) => AGENT_NAMES[a] || a).join(' + ');
  return ide ? `${names} in ${EDITOR_NAMES[ide] || ide}` : names;
}

/** The agents a start option names: one, a list, or none (the config's). */
export function agentList(agent: string | string[] | null | undefined): string[] {
  if (!agent) return [];
  return (Array.isArray(agent) ? agent : agent.split(',')).map((a) => a.trim()).filter(Boolean);
}

/** The `-s` items: the start's own, and the session's own git tokens (a list of mappings, too much for --git). */
function settingItems(options: Partial<StartSessionOptions>): string[] {
  const items = [...(options.settings || [])];
  if (options.git_tokens?.length) items.push(`git.credentials+=${JSON.stringify(options.git_tokens)}`);
  return items;
}

// The config sections whose other keys an option of `cactus start` takes as KEY=VALUE items (src/cli.py GROUPED_OPTIONS).
const SECTION_OPTIONS: Record<string, string> = { budget: '-b', egress: '--egress', git: '--git', analysis: '--scan' };

/** A `-s section.key=value` item as [the section's option, its `key=value` item]; null for any other (or one with a comma, which would split). */
function sectionItem(setting: string): [string, string] | null {
  const m = /^([a-z_]+)\.([a-z_]+)(\+?=)(.*)$/s.exec(setting.trim());
  if (!m || !SECTION_OPTIONS[m[1]] || m[4].includes(',')) return null;
  return [SECTION_OPTIONS[m[1]], `${m[2]}${m[3]}${m[4]}`];
}

/** `--git` items: the tokens chosen (the session's own always kept, as the backend does), identity, SSH key, host config, clone mode. */
function gitItems(options: Partial<StartSessionOptions>): string[] {
  const items: string[] = [];
  if (options.git_credentials) {
    const hosts = [...new Set([...options.git_credentials, ...(options.git_tokens || []).map((t) => t.host)])];
    items.push(...(hosts.length ? prefixed('token', hosts) : ['token=none']));
  }
  const identity = options.git_identity;
  if (identity) items.push(`identity=${typeof identity === 'string' ? identity : `${identity.name} <${identity.email}>`}`);
  if (options.git_ssh_key === false) items.push('ssh_key=false');
  items.push(...prefixed('host_config', options.git_host_config));
  if (options.git_clone != null) items.push(`clone=${options.git_clone}`);
  items.push(...prefixed('push_branches', options.git_push_branches));
  return items;
}
