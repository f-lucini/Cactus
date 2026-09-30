/**
 * The `cactus start` command line equivalent to a set of start options: shown
 * under Advanced in the session form and next to "Start again" on a finished
 * session (whose options are the record the backend kept in meta.json).
 */

import type { StartSessionOptions } from './types';

export function shellQuote(value: string): string {
  return /^[A-Za-z0-9_./:=@,-]+$/.test(value) ? value : `'${value.replace(/'/g, "'\\''")}'`;
}

export function cliCommand(options: Partial<StartSessionOptions>, createWorkspace = false): string {
  const parts = ['cactus start'];
  if (options.config_path) parts.push('-c', shellQuote(options.config_path));
  if (options.org) parts.push('--org', shellQuote(options.org));
  if (options.no_aws) parts.push('--no-aws');
  else for (const p of options.permissions || []) parts.push('-p', shellQuote(p));
  for (const f of options.policy_files || []) parts.push('--policy-file', shellQuote(f));
  for (const r of options.roles || []) parts.push('--role', shellQuote(r));
  if (options.region) parts.push('--region', options.region);
  if (options.ask_access != null) parts.push('--ask-access', String(options.ask_access));
  if (options.escalation_guard) parts.push('--escalation-guard', options.escalation_guard);
  if (options.egress) parts.push('--egress', options.egress);
  const agents = agentList(options.agent);
  if (agents.length) parts.push('--agent', agents.join(','));
  if (options.ide) parts.push('--ide', options.ide);
  for (const e of options.extensions || []) parts.push('--extension', shellQuote(e));
  for (const t of options.tools || []) parts.push('--tool', shellQuote(t));
  if (options.report_after != null) parts.push('--report-after', String(options.report_after));
  if (options.monitor_every != null) parts.push('--monitor-every', String(options.monitor_every));
  if (options.token_budget != null) parts.push('--token-budget', String(options.token_budget));
  if (options.aws_budget != null) parts.push('--aws-budget', String(options.aws_budget));
  for (const item of settingItems(options)) parts.push('--set', shellQuote(item));
  const tokens = gitTokenHosts(options);
  if (tokens) parts.push(...(tokens.length ? tokens.flatMap((h) => ['--git-token', h]) : ['--git-token', 'none']));
  if (options.launch_ide === false) parts.push('--no-ide');
  if (createWorkspace) parts.push('--yes');
  parts.push(options.workspace ? shellQuote(options.workspace) : '<workspace>');
  return parts.join(' ');
}

// Display names; the server's config route has the full records (defaults.agents, defaults.ides).
const AGENT_NAMES: Record<string, string> = { 'claude-code': 'Claude Code', codex: 'Codex' };
const EDITOR_NAMES: Record<string, string> = { vscode: 'VS Code', cursor: 'Cursor', kiro: 'Kiro' };

/** "Claude Code + Codex in VS Code": what a session ran, or '' when the server did not say. */
export function agentsAndEditor(agents?: string[] | null, ide?: string | null): string {
  // No agent: the editor's own AI (a record from before the agents were listed has an editor too, and one agent).
  if (!agents?.length) return ide ? `${EDITOR_NAMES[ide] || ide}'s own AI` : '';
  const names = agents.map((a) => AGENT_NAMES[a] || a).join(' + ');
  return ide ? `${names} in ${EDITOR_NAMES[ide] || ide}` : names;
}

/** The agents a start option names: one, a list, or none (the config's). */
export function agentList(agent: string | string[] | null | undefined): string[] {
  if (!agent) return [];
  return (Array.isArray(agent) ? agent : agent.split(',')).map((a) => a.trim()).filter(Boolean);
}

/**
 * The `--set` items of a start: its own, then the ones the form's settings
 * stand for, as the backend applies them (api/routes/sessions.py).
 */
function settingItems(options: Partial<StartSessionOptions>): string[] {
  const items = [...(options.settings || [])];
  const lists: [string, string[] | undefined][] = [
    ['egress.allow', options.egress_allow], ['egress.deny', options.egress_deny],
    ['egress.undeny', options.egress_undeny], ['git.host_config', options.git_host_config],
  ];
  for (const [key, values] of lists) for (const v of values || []) items.push(`${key}+=${v}`);
  if (options.egress_packages != null) items.push(`egress.packages=${options.egress_packages}`);
  const identity = options.git_identity;
  if (identity) items.push(`git.identity=${typeof identity === 'string' ? identity : JSON.stringify(identity)}`);
  for (const token of options.git_tokens || []) items.push(`git.credentials+=${JSON.stringify(token)}`);
  if (options.git_ssh_key === false) items.push('git.ssh_key=');
  return items;
}

/** The --git-token hosts: the config's tokens chosen, and the session's own, which the backend always keeps. */
function gitTokenHosts(options: Partial<StartSessionOptions>): string[] | null {
  if (!options.git_credentials) return null;
  return [...new Set([...options.git_credentials, ...(options.git_tokens || []).map((t) => t.host)])];
}
