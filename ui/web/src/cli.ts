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
  if (options.agent) parts.push('--agent', options.agent);
  if (options.ide) parts.push('--ide', options.ide);
  for (const e of options.extensions || []) parts.push('--extension', shellQuote(e));
  for (const t of options.tools || []) parts.push('--tool', shellQuote(t));
  if (options.report_after != null) parts.push('--report-after', String(options.report_after));
  if (options.monitor_every != null) parts.push('--monitor-every', String(options.monitor_every));
  if (options.launch_ide === false) parts.push('--no-ide');
  if (createWorkspace) parts.push('--yes');
  parts.push(options.workspace ? shellQuote(options.workspace) : '<workspace>');
  return parts.join(' ');
}

/**
 * The settings of a start that `cactus start` has no flag for (extra egress
 * hosts, the git identity and tokens), spelled as the config keys they are
 * laid over: shown next to the command, which cannot carry them.
 */
export function sessionSettings(options: Partial<StartSessionOptions>): string[] {
  const lines: string[] = [];
  if (options.egress_allow?.length) lines.push(`egress.allow: + ${options.egress_allow.join(', ')}`);
  if (options.egress_deny?.length) lines.push(`egress.deny: + ${options.egress_deny.join(', ')}`);
  if (options.egress_packages != null) lines.push(`egress.packages: ${options.egress_packages}`);
  const identity = options.git_identity;
  if (identity) lines.push(`git.identity: ${typeof identity === 'string' ? identity : `${identity.name} <${identity.email}>`}`);
  if (options.git_host_config?.length) lines.push(`git.host_config: + ${options.git_host_config.join(', ')}`);
  if (options.git_credentials) lines.push(`git.credentials: ${options.git_credentials.join(', ') || 'none'} only`);
  if (options.git_ssh_key === false) lines.push('git.ssh_key: not copied');
  return lines;
}
