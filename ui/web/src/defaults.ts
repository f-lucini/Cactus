/**
 * What a session gets by default for the agents and the editor chosen, as the
 * server decides it (config.py, egress.py): the forms show it before the
 * start, for the choice in the form rather than the config's alone.
 */

import type { AnalysisEngine, ConfigResponse, ExfiltrationGuard } from './types';

type Defaults = ConfigResponse['defaults'];

/** The editor brings its own AI (Cursor, Kiro): a session then gets no agent unless one is chosen. */
export function editorHasOwnAi(defaults: Defaults | undefined, ide: string): boolean {
  return !!defaults?.ides?.find((i) => i.value === ide)?.own_ai;
}

/** The agents a session gets when none is ticked: the file's, else none with Cursor and Kiro, else Claude Code. */
export function defaultAgents(config: ConfigResponse | null | undefined, ide: string): string[] {
  if (!config) return ['claude-code'];
  if (config.agents_set) return config.agents ?? [config.agent];
  return editorHasOwnAi(config.defaults, ide) ? [] : ['claude-code'];
}

/** The extensions installed whatever the config says: the agents' own, and what the editor adds (Live Preview in VS Code). */
export function builtinExtensions(defaults: Defaults | undefined, agents: string[], ide: string): string[] {
  const own = agents.map((a) => defaults?.agents?.find((x) => x.value === a)?.extension).filter((e): e is string => !!e);
  const editor = defaults?.editor_extensions?.[ide] ?? (editorHasOwnAi(defaults, ide) ? [] : ['ms-vscode.live-server']);
  return [...new Set([...own, ...editor])];
}

/**
 * The hosts an allowlist session always reaches: AWS, the agents' sign-in and
 * API (none on Bedrock, where the model is an AWS endpoint), the editor's
 * servers (and Kiro's own AI), and the package registries when they are on.
 */
export function builtinEgressHosts(defaults: Defaults | undefined, agents: string[], ide: string,
                                   bedrock: boolean, packages: boolean): string[] {
  const b = defaults?.egress_builtin;
  if (!b) return [];
  return [...new Set([
    ...b.aws,
    ...(bedrock ? [] : agents.flatMap((a) => b.agent_hosts?.[a] ?? [])),
    ...(b.editor_hosts?.[ide] ?? b.editor),
    ...(packages ? b.packages : []),
  ])];
}

/**
 * Where the analyses run for a session of these agents (config.sandbox_engine_for):
 * bedrock when the config says so; otherwise the preferred CLI when its agent is
 * there, else Claude when Claude Code is, else Codex when Codex is; with no
 * agent at all, the preferred CLI when the config names one, else the same over
 * the agents the config names (Claude Code when none).
 */
export function analysisEngineFor(config: ConfigResponse | null | undefined, agents: string[]): AnalysisEngine {
  if (config?.analysis.engine === 'bedrock') return 'bedrock';
  const preferred = config?.analysis.engine_preference;
  if (!agents.length && (preferred === 'claude' || preferred === 'codex')) return preferred;
  const chosen = agents.length ? agents : (config?.config_agents?.length ? config.config_agents : ['claude-code']);
  const present: Record<string, boolean> = { claude: chosen.includes('claude-code'), codex: chosen.includes('codex') };
  if (preferred && present[preferred]) return preferred;
  return present.claude ? 'claude' : present.codex ? 'codex' : 'claude';
}

/**
 * Whether the deny list takes `host` back (an entry, or a pattern of the
 * allowlist's own form): the proxy checks the deny list first, so a denied
 * host stays unreachable whatever allows it. `*` matches any characters, dots
 * included, as the proxy's matching does.
 */
export function deniedBy(host: string, deny: string[]): boolean {
  // The deny entries are the user's own config, escaped; host names are at most 253 characters.
  // nosemgrep: detect-non-literal-regexp
  return deny.some((d) => d === host || new RegExp(`^${d.split('*').map((p) => p.replace(/[.+?^${}()|[\]\\]/g, '\\$&')).join('.*')}$`, 'i').test(host));
}

// What ✕ on a built-in deny entry does, and what a lifted one means (the session form and Settings).
export const LIFT_TITLE = 'lifts it (egress.undeny): the session can then reach such endpoints, which anyone can own, so data can leave through them';
export const LIFTED_TITLE = 'Lifted by egress.undeny: reachable, although anyone can own such an endpoint';

/** `-<id>` in `extensions` or `tools` leaves a removable built-in one out (config.py, REMOVABLE_EXTENSIONS and _TOOLS). */
export function leftOut(list: string[]): string[] {
  return list.filter((x) => x.startsWith('-')).map((x) => x.slice(1));
}

/** The entries of `extensions` or `tools` that add one. */
export function addedOnly(list: string[]): string[] {
  return list.filter((x) => !x.startsWith('-'));
}

// The exfiltration guard's levels (exfiltration.py), as the session form and Settings show them.
export const EXFILTRATION_LABELS: Record<ExfiltrationGuard, string> = { off: 'Off', org: 'Organization', account: 'Account' };
const EXFILTRATION_DESCRIPTIONS: Record<ExfiltrationGuard, string> = {
  off: 'AWS calls may copy data to any account.',
  org: "Data written only to your organization's accounts; nothing shared or made public.",
  account: "Data written only to the profile's own account; nothing shared or made public.",
};

/** What a level does, in a few words, and what its statements take of the guard layer (a layer of its own). */
export function exfiltrationHint(level: ExfiltrationGuard, defaults: Defaults | undefined): string {
  const chars = level !== 'off' ? defaults?.exfiltration_costs?.[level] : undefined;
  return EXFILTRATION_DESCRIPTIONS[level] + (chars && defaults ? ` ${chars} of ${defaults.inline_policy_max_chars} guard-layer characters.` : '');
}

export const LEAVE_OUT_TITLE = 'leaves it out (a -<id> entry)';
export const LEFT_OUT_TITLE = 'Left out by a -<id> entry';

/** Shown wherever an AWS budget is set: the figure is easy to over-trust (docs/budget.md#what-the-aws-estimate-does-not-see). */
export const AWS_ESTIMATE_WARNING = 'Approximate: estimated from list prices, from the session\'s own management events '
  + 'in CloudTrail (its profiles\' regions and us-east-1). It misses data events (S3 objects, Lambda invocations, '
  + 'DynamoDB items…), usage billed without a call (data transfer, storage over time, requests), resources other '
  + 'services start for you, discounts and the free tier. Check the Billing console; use AWS Budgets or a spend limit for limits that must hold.';
