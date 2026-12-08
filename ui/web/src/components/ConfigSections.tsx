/**
 * The settings of the configuration file, by section: each page's Configure
 * tab shows its own sections (Local the agent and the container, Remote its
 * sessions, Permissions the policies and requests...), Settings the rest.
 *
 * Every section edits the draft held by the config store (configStore.tsx):
 * the file being edited, main or an organization's. A field the file does not
 * set shows the value that applies (from the main config for an organization,
 * else the built-in default) as its placeholder. Text stays short: the key,
 * its plain-English name, and only what the choice needs; the guide explains.
 * What a page's context bar holds is not repeated here, and what is shown
 * follows the bars' choices (bars.ts, withChoices): Codex chosen in the Local
 * bar shows Codex's model, an allowlist chosen in the Guardrails bar its hosts.
 */

import { createContext, useContext, useId, type CSSProperties, type ReactNode } from 'react';
import type { AnalysisEngine, ExfiltrationGuard, GitCredential, PolicyRule, PolicySpec, RemoteTemplate } from '../types';
import { Button, DefaultSelect, Field, colors, s } from '../ui';
import { changedUnder, useConfig } from '../configStore';
import { AWS_MCP_TOOLS, asList, asRecord, egressWith, fileAgentList, getPath, parseList, type Data } from '../configData';
import { withChoices } from '../bars';
import { RemoteCleanup } from './RemoteCleanup';
import { RemoteSetup } from './RemoteSetup';
import { InlinePolicyInput } from './PolicyJsonModal';
import { CeilingSelect } from './ProfilePicker';
import { BuiltInList, ListEditor } from './ListEditor';
import { GitCredentialsEditor } from './GitCredentialsEditor';
import { HostCanaries } from './HostCanaries';
import { TemplatesEditor } from './TemplatesEditor';
import { AWS_ESTIMATE_WARNING, builtinEgressHosts, builtinExtensions, deniedBy, editorHasOwnAi, EXFILTRATION_LABELS, exfiltrationHint, LIFT_TITLE, LIFTED_TITLE } from '../defaults';

const EXTENSION_ID = /^[A-Za-z0-9][A-Za-z0-9-]{0,63}\.[A-Za-z0-9][A-Za-z0-9-]{0,63}$/;
const PACKAGE_NAME = /^[a-z0-9][a-z0-9+.-]{1,63}$/;
const IAM_ACTION = /^[a-zA-Z0-9-]{1,64}:[a-zA-Z0-9]{1,128}$/;
// git.push_branches: a branch name or glob (config.py, PUSH_BRANCH_PATTERN).
const BRANCH_GLOB = /^[A-Za-z0-9._*?][A-Za-z0-9._/*?-]{0,199}$/;
// A folder path a mount can carry (config.py parse_read_only_folders: no comma, no quote).
const FOLDER_PATH = /^[^,"\n\r]{1,1024}$/;
// allowed_tools: a tool name as the agents' hooks give it, or a glob (config.py, AGENT_TOOL_PATTERN).
const TOOL_NAME = /^[A-Za-z0-9_.:*?[\]-]{1,128}$/;
// What switching the list on starts from: Claude Code's file and shell tools.
const STARTER_TOOLS = ['Read', 'Edit', 'Write', 'Glob', 'Grep', 'Bash', 'TodoWrite'];
const EGRESS_HOST = /^(\*\.)?[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)+$/;
const GIT_CONFIG_KEY = /^[A-Za-z][A-Za-z0-9-]*(\.[^\s\\"[\]]{1,128})?\.[A-Za-z][A-Za-z0-9-]*$/;
// canaries.host.user_files: the files of the user's a host canary line may go in (config.py CANARY_USER_FILES).
const CANARY_USER_FILES = ['~/.aws/config', '~/.aws/credentials', '~/.ssh/config'];

export type SectionId = 'aws' | 'policies' | 'requests' | 'agents' | 'network' | 'git' | 'tools' | 'canaries'
  | 'monitoring' | 'analysis' | 'remote' | 'templates' | 'channel' | 'resume' | 'resume-remote' | 'advanced';

/** Each section: its title, the guide page that explains it, the keys it edits (for its unsaved mark) and its page. */
export const SECTIONS: Record<SectionId, { title: string; doc: string; paths: string[][]; page: string }> = {
  aws: { title: 'AWS access', doc: 'cli#working-with-several-accounts', page: '#/settings/aws',
    paths: [['profiles'], ['default_profile'], ['region'], ['role_name'], ['roles']] },
  policies: { title: 'Session policies', doc: 'session-policies', page: '#/permissions/configure',
    paths: [['policies'], ['escalation_guard'], ['mcp_only'], ['ceiling'], ['destructive_guard'], ['destructive_tag']] },
  requests: { title: 'Permission requests', doc: 'permission-requests', page: '#/permissions/configure',
    paths: [['ask_access'], ['editor'], ['policy_validation']] },
  agents: { title: 'Agent, editor and container', doc: 'agents-and-editors', page: '#/sessions/configure',
    paths: [['agent'], ['ide'], ['attach'], ['auth'], ['extensions'], ['tools'], ['dockerfile'], ['agent_cli'], ['lock_installs'],
      ['models'], ['read_only_folders']] },
  network: { title: 'Network', doc: 'egress', page: '#/guardrails/network', paths: [['egress']] },
  git: { title: 'Git', doc: 'git', page: '#/guardrails/git', paths: [['git']] },
  tools: { title: "Agent's tools", doc: 'container#limiting-the-agents-tools', page: '#/guardrails/tools', paths: [['allowed_tools']] },
  canaries: { title: 'Canaries (experimental)', doc: 'canaries', page: '#/guardrails/canaries', paths: [['canaries']] },
  monitoring: { title: 'Live monitoring and budget', doc: 'reports', page: '#/reports/configure',
    paths: [['analysis', 'monitor_minutes'], ['analysis', 'notify'], ['budget']] },
  analysis: { title: 'Reports', doc: 'reports', page: '#/reports/configure',
    paths: [['analysis', 'auto_minutes'], ['analysis', 'level'], ['analysis', 'engine'], ['analysis', 'profile'], ['analysis', 'region'], ['logging_account']] },
  remote: { title: 'Account and instances', doc: 'remote', page: '#/remote/configure', paths: [['remote']] },
  templates: { title: 'Templates', doc: 'remote', page: '#/remote/templates', paths: [['remote', 'templates'], ['remote', 'template']] },
  channel: { title: 'Mobile', doc: 'telegram', page: '#/mobile/configure', paths: [['channel']] },
  // Each page its own sessions' choice: Local the local one, Remote the remote one.
  resume: { title: 'Usage limits', doc: 'usage-limits', page: '#/sessions/configure',
    paths: [['resume', 'local'], ['resume', 'permissions'], ['resume', 'message']] },
  'resume-remote': { title: 'Usage limits', doc: 'usage-limits', page: '#/remote/configure',
    paths: [['resume', 'remote']] },
  advanced: { title: 'Advanced', doc: 'configuration#9-advanced', page: '#/settings/advanced',
    paths: [['orgs_dir'], ['assistant'], ['assistant_model'], ['assistant_code'], ['update_check'], ['cleanup'],
      ['debug_renewal_seconds']] },
};

// What each key is, in plain English, before the key itself (which stays the field's label).
export const KEY_TITLES: Record<string, string> = {
  default_profile: 'Default profile', region: 'Region', role_name: 'Cactus role (optional)',
  ceiling: 'Ceiling', destructive_guard: 'Deletion guard', destructive_tag: 'Tag at creation',
  'policies.default': 'Default session policy', 'policies.rules': 'Policy rules',
  escalation_guard: 'Escalation guard', mcp_only: 'AWS through MCP only',
  ask_access: 'Permission requests', editor: 'Editor for requests',
  'policy_validation.validate': 'Validate requests', 'policy_validation.auto_fix': 'Fix requests automatically',
  'policy_validation.check_access_not_granted': 'Check access not granted', 'policy_validation.critical_actions': 'Critical actions',
  agent: 'Coding agents', ide: 'Editor', attach: 'Attach with', 'auth.mode': 'Sign-in', 'auth.agent_profile': 'Bedrock profile',
  'auth.region': 'Bedrock region', 'auth.model': 'Model', 'auth.host_login': "This computer's sign-in", extensions: 'Extensions', tools: 'Tools in the image',
  agent_cli: 'Agent CLI in the terminal', lock_installs: 'Lock installs', read_only_folders: 'Read-only folders',
  dockerfile: 'Your own Dockerfile', 'cleanup.auto': 'Clean up images after a session',
  'cleanup.images_days': 'Remove images unused for (days)',
  'egress.mode': 'Network', 'egress.packages': 'Package registries', 'egress.analysis': 'Confine the analysis sandbox',
  'egress.exfiltration_guard': 'Exfiltration guard',
  'egress.allow': 'Allowed hosts', 'egress.deny': 'Denied hosts', 'egress.upstream': 'Upstream proxy', 'egress.upstream_credentials': 'Upstream proxy sign-in',
  'git.identity': 'Identity', 'git.identity.name': 'Name', 'git.identity.email': 'Email', 'git.credentials': 'HTTPS tokens',
  'git.clone': 'Clone mode', 'git.push_branches': 'Branches it may push back', 'git.host_config': 'Config carried over',
  'git.ssh_key': 'SSH key',
  'analysis.auto_minutes': 'Scan after the session', 'analysis.monitor_minutes': 'Live monitoring', 'analysis.level': 'Level',
  'analysis.notify': 'Notify on danger', 'budget.agent_tokens': 'Token budget', 'budget.aws_usd': 'AWS budget (USD)',
  'budget.pricing_profile': 'Pricing profile', 'budget.enforce': 'Over budget', 'analysis.engine': 'Model for the analyses',
  'analysis.profile': 'Nova profile', 'analysis.region': 'Nova region',
  'logging_account.profile': 'Log archive profile', 'logging_account.region': 'Log archive region',
  'athena.database': 'Database', 'athena.table': 'Table', 'athena.workgroup': 'Workgroup', 'athena.output_location': 'Results location',
  'athena.timeout_seconds': 'Timeout (seconds)', 'athena.organization_id': 'Organization id',
  'athena.cloudtrail_bucket': 'CloudTrail bucket', 'athena.cloudtrail_prefix': 'CloudTrail prefix',
  orgs_dir: 'Organizations folder', assistant: 'Help assistant', assistant_model: "Help assistant's model",
  assistant_code: 'Help assistant reads the source', update_check: 'Check for updates',
  debug_renewal_seconds: 'Renewal threshold (testing)',
  allowed_tools: "Agent's allowed tools",
  'canaries.container.aws': 'AWS decoys', 'canaries.container.network': 'Network decoys',
  'canaries.host.cactus_files': "In Cactus's configuration", 'canaries.host.user_files': 'In your files',
  'remote.profile': 'Account', 'remote.subnet': 'Subnet', 'remote.mobile_signin': 'Sign in on the phone',
  'remote.idle_minutes': 'Stop with no reply (minutes)', 'remote.done_minutes': 'Stop when done (minutes)',
  'remote.max_hours': 'Longest run (hours)',
  'remote.agent_permissions': 'The agent may', 'remote.region': 'Region', 'remote.instance_type': 'Instance type', 'remote.spot': 'Spot',
  'remote.security_group': 'Security group', 'remote.public_subnet': 'Public subnet', 'remote.volume_gb': 'Disk (GB)',
  'remote.end_with_credentials': 'End with the credentials', 'remote.disk_key': 'Disk key', 'remote.folders': 'Folders brought back',
  'remote.git_history': 'Git history',
  'channel.type': 'Service', 'channel.notify': 'Local sessions\' chat', 'channel.commands': 'Commands from the chat', 'channel.totp': 'Ask for a code',
  'channel.agent_replies': "Agent's replies", 'channel.voice': 'Voice messages', 'channel.voice_languages': 'Voice languages',
  'resume.local': 'At the usage limit', 'resume.remote': 'At the usage limit', 'resume.permissions': 'Resumed alone, the agent may',
  'resume.message': 'Message when resuming',
};

/** A settings field: its plain-English title, then the key it edits as the label. */
function KeyField(props: Parameters<typeof Field>[0]) {
  return <Field title={KEY_TITLES[props.label]} {...props} />;
}

export const ENGINE_LABELS: Record<AnalysisEngine, string> = {
  claude: 'Claude, in the sandbox',
  codex: 'Codex, in the sandbox',
  bedrock: 'Amazon Nova on Bedrock',
};
const AI_TITLES: Record<string, string> = { 'claude-code': 'Claude Code', codex: 'Codex', kiro: "Kiro's own AI", cursor: "Cursor's own AI" };
const BUILTIN_DENY_TITLE = 'Built in, allowlist mode only: endpoints anyone can create under amazonaws.com. The AWS APIs stay reachable.';

function spec(value: unknown): PolicySpec {
  const r = asRecord(value);
  return { managed: asList(r.managed), inline: typeof r.inline === 'string' ? r.inline : null };
}

/** The sections shown by the Configure tab. */
const Shown = createContext<Set<SectionId>>(new Set());

/**
 * The given sections of the file being edited. The save bar (ConfigSaveBar)
 * goes with them: the page puts it after.
 */
export function ConfigSections({ sections }: { sections: SectionId[] }) {
  const store = useConfig();
  const { config, data, set, dirty, reload } = store;
  const org = store.target;
  const rulesId = useId(); // each rule's match label points at `${rulesId}${index}`
  if (!config) return <ConfigLoading />;

  const d = config.defaults;
  const la = config.logging_account;
  const policies = asRecord(data.policies);
  const defaultSpec = 'default' in policies ? (policies.default === null ? null : spec(policies.default)) : config.policies.default;
  const rules: PolicyRule[] = (Array.isArray(policies.rules) ? (policies.rules as unknown[]) : []).map((r) => {
    const rec = asRecord(r);
    return { match: asList(rec.match), ...spec(rec) };
  });
  // What the fields that follow a choice read: the draft with the bars' choices laid over it.
  const view: Data = withChoices(config, data, store.choices);
  const auth = asRecord(view.auth);
  const mcpOnly = (view.mcp_only ?? config.mcp_only) === true;
  const bedrockMode = (typeof view.auth === 'string' ? view.auth : auth.mode ?? config.auth.mode) === 'bedrock';
  // The agents and the editor the bars and the form give (the file's, else what applies), for the lists that follow them.
  const fileAgents = fileAgentList(view.agent);
  const ide = typeof view.ide === 'string' && view.ide ? view.ide : config.ide;
  // `agent: none` (or []): the editor's own AI only. Not set: none with Cursor and Kiro, else Claude Code.
  const fileNone = (Array.isArray(view.agent) && view.agent.length === 0) || fileAgents.join(',') === 'none';
  const ownAi = editorHasOwnAi(d, ide);
  const defaultAgentList = ownAi ? [] : ['claude-code'];
  const agents = fileNone ? [] : fileAgents.length ? fileAgents : defaultAgentList;
  // A remote session with no agent runs Cursor's or Kiro's own CLI (remote_agent in src/remote.py).
  const nativeCli = agents.length === 0 && (ide === 'cursor' || ide === 'kiro');
  // Unless the file (or the Analysis bar) names one, the analyses run on Nova when it names Nova's profile,
  // else on the agents' own CLI, which signs in as they do (also on Bedrock): the sign-in does not choose.
  const analysisEngine = String(getPath(view, ['analysis', 'engine'])
    ?? (getPath(view, ['analysis', 'profile']) ? 'bedrock'
      : agents.includes('claude-code') || !agents.includes('codex') ? 'claude' : 'codex'));
  // Model and effort for the agents the file gives and the editor's own AI, each once (the bar chooses them).
  const modelAgents = d.model_agents.filter((a) => agents.includes(a) || (a === ide && ownAi));
  const egressBuiltin = builtinEgressHosts(d, agents, ide, bedrockMode,
    (getPath(view, ['egress', 'packages']) ?? config.egress.packages) !== false);
  // A built-in host taken back is still a `deny` entry, shown once: struck in egress.allow, where ↺ gives it back.
  const shownInDeny = (h: string) => !egressBuiltin.includes(h);
  const egressDeny = asList(getPath(data, ['egress', 'deny']));
  const egressUndeny = asList(getPath(data, ['egress', 'undeny']));
  const setEgress = (key: string, value: unknown) => set(['egress'], egressWith(data, key, value));
  const egressMode = String(getPath(view, ['egress', 'mode']) ?? (typeof view.egress === 'string' ? view.egress : config.egress.mode));
  // Unset: the main config's for an organization, else account with the allowlist and off without.
  const exfiltrationDefault: ExfiltrationGuard = (org ? config.egress.exfiltration_guard : null)
    ?? (egressMode === 'allowlist' ? 'account' : 'off');
  const exfiltration = (getPath(data, ['egress', 'exfiltration_guard']) as ExfiltrationGuard | undefined) ?? exfiltrationDefault;
  const athenaOn = (getPath(data, ['logging_account', 'athena', 'enabled']) ?? la.athena.enabled) === true;
  // The AWS budget is estimated by live monitoring only.
  const monitorOn = Number(getPath(view, ['analysis', 'monitor_minutes']) ?? config.analysis.monitor_minutes) > 0;
  const aws = (getPath(view, ['budget', 'aws_usd']) ?? config.budget.aws_usd) != null;
  const setPolicies = (patch: Record<string, unknown>) => set(['policies'], { ...policies, ...patch });
  const setRules = (next: PolicyRule[]) =>
    setPolicies({ rules: next.map((r) => ({ match: r.match, managed: r.managed, ...(r.inline ? { inline: r.inline } : {}) })) });
  const onRemoteNetwork = (subnet: string, isPublic: boolean) => {
    // Set up wrote them to the main config: read it again, or, with changes not saved, keep them in the form.
    if (!dirty && !org) { void reload(); return; }
    set(['remote', 'subnet'], subnet);
    set(['remote', 'public_subnet'], isPublic);
  };

  /**
   * A text field: the file's value, or the value that applies as the placeholder.
   * It and `bool` are a Field's children: given the id its label points at.
   */
  const text = (path: string[], placeholder: unknown, props: { mono?: boolean; type?: string } = {}) => (id: string) => {
    const value = getPath(data, path);
    return (
      <input
        id={id}
        type={props.type || 'text'}
        style={{ ...s.input, ...(props.mono ? s.mono : {}) }}
        value={value == null ? '' : String(value)}
        placeholder={placeholder == null || placeholder === '' ? '' : String(placeholder)}
        onChange={(e) => set(path, props.type === 'number' ? (e.target.value === '' ? undefined : Number(e.target.value)) : e.target.value)}
      />
    );
  };
  const bool = (path: string[], effective: boolean) => (id: string) => (
    <BoolSelect id={id} value={getPath(data, path) as boolean | undefined} effective={effective} onChange={(v) => set(path, v)} />
  );
  // resume.local / resume.remote: what happens when the agent stops at its plan's usage limit.
  const atLimit = (path: string[], effective: boolean) => (id: string) => (
    <DefaultSelect id={id} value={String(getPath(data, path) ?? '')} configValue={String(effective)} defaultTag="default"
      onChange={(v) => set(path, v === '' ? undefined : v === 'true')}
      options={[{ value: 'false', label: 'Ask me' }, { value: 'true', label: 'Resume when it resets' }]} />
  );
  // The Remote and Mobile bars show once remote.profile and channel.type are saved: until then their fields are here.
  const remoteBar = !!config.remote.profile;
  const mobileBar = !!config.channel.type;
  // git.identity's name and email: typed in, they make it a {name, email} mapping; both emptied, it is unset (host).
  const identity = asRecord(getPath(data, ['git', 'identity']));
  const identityField = (key: 'name' | 'email', placeholder: string | null | undefined, mono = false) => (id: string) => (
    <input id={id} style={{ ...s.input, ...(mono ? s.mono : {}) }} value={String(identity[key] ?? '')} placeholder={placeholder || ''}
      onChange={(e) => {
        const next = { name: String(identity.name ?? ''), email: String(identity.email ?? ''), [key]: e.target.value };
        set(['git', 'identity'], next.name || next.email ? next : undefined);
      }} />
  );

  return (
    <Shown.Provider value={new Set(sections)}>
      <Section id="aws">
        <div style={GRID}>
          <KeyField label="default_profile" hint="Also the container's [default].">
            {text(['default_profile'], config.default_profile || 'none')}
          </KeyField>
          <KeyField label="region" hint="Empty: each profile's.">{text(['region'], config.region || 'from profile')}</KeyField>
          <KeyField label="role_name" hint="An IAM role deployed in each profile's account, assumed instead of scoping your credentials. Empty: none. Per profile: roles: in the file.">
            {text(['role_name'], 'none: your credentials, scoped', { mono: true })}
          </KeyField>
        </div>
        <div style={s.hint}>
          The agent gets your own permissions for each profile, scoped down: your permissions are the ceiling.
          With a <a href="#/docs/aws-setup#a-cactus-role">cactus role</a>, the role&apos;s own policy is.
        </div>
      </Section>

      <Section id="policies">
        <KeyField label="policies.default" hint="For a profile no rule matches.">
          <label style={{ ...s.checkbox, marginBottom: 8 }}>
            <input type="checkbox" checked={defaultSpec !== null} onChange={(e) => setPolicies({ default: e.target.checked ? { managed: d.policies.default.managed } : null })} />
            Provide a default policy
          </label>
          {defaultSpec !== null && (
            <SpecEditor value={defaultSpec} placeholderManaged={d.policies.default.managed.join('\n')} onChange={(v) => setPolicies({ default: { managed: v.managed, ...(v.inline ? { inline: v.inline } : {}) } })} />
          )}
        </KeyField>
        <KeyField label="policies.rules" hint="First match wins.">
          {rules.map((rule, i) => (
            <div key={i} style={{ border: `1px solid ${colors.border}`, borderRadius: 6, padding: 10, marginBottom: 8 }}>
              <div style={{ ...s.row, justifyContent: 'space-between', marginBottom: 6 }}>
                <strong style={{ fontSize: 13 }}>Rule {i + 1}</strong>
                <Button small kind="danger" onClick={() => setRules(rules.filter((_, j) => j !== i))}>Remove</Button>
              </div>
              <label htmlFor={`${rulesId}${i}`} style={s.label}>match (profile globs, comma separated)</label>
              <input id={`${rulesId}${i}`} style={{ ...s.input, marginBottom: 8 }} value={rule.match.join(', ')} placeholder="dev-*, sandbox" onChange={(e) => setRules(rules.map((r, j) => (j === i ? { ...r, match: parseList(e.target.value) } : r)))} />
              <SpecEditor value={rule} onChange={(v) => setRules(rules.map((r, j) => (j === i ? { ...r, ...v } : r)))} />
            </div>
          ))}
          <Button small onClick={() => setRules([...rules, { match: [], managed: [], inline: null }])}>+ Add rule</Button>
        </KeyField>
        <KeyField label="mcp_only">
          {bool(['mcp_only'], config.mcp_only ?? false)}
        </KeyField>
        <div style={GRID}>
          <KeyField label="destructive_guard">
            {(id) => (
              <DefaultSelect id={id} value={String(getPath(data, ['destructive_guard']) ?? '').replace('tagged', 'own')} configValue="off"
                defaultTag="default" onChange={(v) => set(['destructive_guard'], v === '' ? undefined : v)}
                options={[{ value: 'off', label: 'Allowed' }, { value: 'on', label: 'Denied' },
                  { value: 'own', label: 'Only what the agent creates' }]} />
            )}
          </KeyField>
          <KeyField label="destructive_tag" hint="With 'Only what the agent creates': the tag its EC2, ELB, EFS and VPC Lattice resources get at creation.">
            {text(['destructive_tag'], 'workspace=workspace-<workspace>', { mono: true })}
          </KeyField>
          {(() => {
            const ceiling = getPath(data, ['ceiling']);
            // One per profile glob (ceiling: {glob: policy}): shown, and edited in the file.
            return ceiling && typeof ceiling === 'object' ? (
              <KeyField label="ceiling" hint="One per profile glob, first match wins: edit it in the file.">
                {(id) => <input id={id} style={{ ...s.input, ...s.mono }} disabled
                  value={Object.entries(ceiling as Record<string, unknown>).map(([g, c]) => `${g}: ${c ?? 'none'}`).join(', ')} />}
              </KeyField>
            ) : (
              <KeyField label="ceiling" hint="Scoped credentials: no session policy or grant goes past it. Per profile, a mapping in the file.">
                {(id) => <CeilingSelect id={id} value={String(ceiling ?? '')} policies={d.common_policies} saved={[]}
                  configValue="none" defaultTag="default" onChange={(v) => set(['ceiling'], v === '' || v === 'none' ? undefined : v)} />}
              </KeyField>
            );
          })()}
        </div>
      </Section>

      <Section id="requests">
        <div style={GRID}>
          <KeyField label="editor" hint="For a request edited in the terminal.">
            {text(['editor'], config.editor || '$VISUAL / $EDITOR / nano / vi')}
          </KeyField>
        </div>
        <Sub title="IAM Access Analyzer checks">
          {!Number(getPath(view, ['analysis', 'auto_minutes']) ?? config.analysis.auto_minutes) && (
            <div style={{ ...s.hint, marginTop: 0, marginBottom: 8 }}>
              Off while the scan after a session is off (<a href="#/reports">Analysis</a>).
            </div>
          )}
          <div style={GRID}>
            <KeyField label="policy_validation.check_access_not_granted" hint="Billed per call.">
              {bool(['policy_validation', 'check_access_not_granted'], config.policy_validation.check_access_not_granted)}
            </KeyField>
          </div>
          <KeyField label="policy_validation.critical_actions" hint="service:Action, at most 100.">
            {(id) => <ListEditor
              id={id}
              fixed={[]}
              value={asList(getPath(data, ['policy_validation', 'critical_actions']))}
              onChange={(v) => set(['policy_validation', 'critical_actions'], v)}
              placeholder={`e.g. ${config.policy_validation.critical_actions.slice(0, 2).join(', ')}`}
              emptyLabel={`not set here: ${config.policy_validation.critical_actions.length} built-in actions apply`}
              pattern={IAM_ACTION}
              hint="service:Action"
            />}
          </KeyField>
        </Sub>
      </Section>

      <Section id="agents">
        {!bedrockMode && (
          <div style={GRID}>
            <KeyField label="auth.host_login" hint="Separate: the containers sign in on their own; this computer's login is never read nor written. Share: the login you made on this computer starts the containers, and Claude Code's and Codex's are kept alive here by writing a session's newer login back; a session could then plant a login of another account on this computer (see Agent sign-in).">
              {(id) => (
                <DefaultSelect id={id} value={String(getPath(data, ['auth', 'host_login']) ?? '')}
                  configValue={config.auth.host_login ?? 'separate'} defaultTag="default"
                  onChange={(v) => set(['auth'], {
                    ...(typeof data.auth === 'string' ? { mode: data.auth } : asRecord(data.auth)),
                    host_login: v === '' ? undefined : v,
                  })}
                  options={[{ value: 'separate', label: 'Separate sign-in' },
                    { value: 'share', label: 'Share with this computer' }]} />
              )}
            </KeyField>
          </div>
        )}
        {bedrockMode && (
          <div style={GRID}>
            <KeyField label="auth.agent_profile" hint="Its temporary credentials reach the container, scoped down to calling models.">
              {text(['auth', 'agent_profile'], config.auth.agent_profile || 'required', { mono: true })}
            </KeyField>
            <KeyField label="auth.region" hint="Empty: the profile's.">
              {text(['auth', 'region'], config.auth.region || 'from profile')}
            </KeyField>
            <KeyField label="auth.model">
              {text(['auth', 'model'], config.auth.model || "the agent's default", { mono: true })}
            </KeyField>
          </div>
        )}
        {modelAgents.length > 0 && (
          <Sub title="Model and effort">
            <div style={GRID}>
              {modelAgents.map((agent) => {
                // The agent's own levels (none for Cursor: its model's variant), and the file's value whatever it is.
                const current = String(getPath(data, ['models', agent, 'effort']) ?? '');
                const levels = [...new Set([...(d.agent_efforts?.[agent] ?? d.effort_levels), ...(current ? [current] : [])])];
                return (
                  <Field key={agent} title={AI_TITLES[agent] ?? agent} label={`models.${agent}`} hint={d.model_lists?.[agent]}>
                    {(id) => (
                      <div style={{ ...s.row, gap: 6 }}>
                        <input id={id} style={{ ...s.input, ...s.mono }} placeholder="default; any model" list={`${id}-models`}
                          value={String(getPath(data, ['models', agent, 'model']) ?? '')}
                          onChange={(e) => set(['models', agent, 'model'], e.target.value || undefined)} />
                        <datalist id={`${id}-models`}>
                          {(d.model_suggestions?.[agent] || []).map((m) => <option key={m} value={m} />)}
                        </datalist>
                        {levels.length > 0 && (
                          <select aria-label={`models.${agent}.effort`} style={{ ...s.input, maxWidth: 110 }} value={current}
                            onChange={(e) => set(['models', agent, 'effort'], e.target.value || undefined)}>
                            <option value="">default</option>
                            {levels.map((level) => <option key={level} value={level}>{level}</option>)}
                          </select>
                        )}
                      </div>
                    )}
                  </Field>
                );
              })}
            </div>
          </Sub>
        )}
        <Sub title="Container">
          <div style={GRID}>
            <KeyField label="agent_cli">
              {bool(['agent_cli'], config.agent_cli)}
            </KeyField>
            <KeyField label="lock_installs">
              {bool(['lock_installs'], config.lock_installs ?? false)}
            </KeyField>
          </div>
          <div style={GRID}>
            <KeyField label="extensions" hint="publisher.name">
              {(id) => <BuiltInList id={id} fixed={builtinExtensions(d, agents, ide)} fixedTitle="Built in, for the agents and the editor of the bar"
                removable={d.removable_extensions || []} list={asList(data.extensions)} onChange={(v) => set(['extensions'], v)}
                placeholder="e.g. ms-python.python" pattern={EXTENSION_ID} hint="publisher.name" />}
            </KeyField>
            <KeyField label="tools" hint="Ubuntu packages; a new set builds a new image once.">
              {(id) => <BuiltInList id={id} fixed={d.builtin_tools} fixedTitle="Built in" removable={d.removable_tools || []}
                list={asList(data.tools)} onChange={(v) => set(['tools'], v)}
                placeholder="e.g. jq" pattern={PACKAGE_NAME} hint="an Ubuntu package name" />}
            </KeyField>
            <KeyField label="dockerfile" hint="~/.cactus/dockerfiles/<name>.Dockerfile, without FROM: built on the tools image.">
              {text(['dockerfile'], config.dockerfile || 'none', { mono: true })}
            </KeyField>
          </div>
          <div style={GRID}>
            <KeyField label="read_only_folders"
              hint="Other repositories or docs every session's agent may read, at /read-only/<name>; never your home or its ~/.aws, ~/.ssh.">
              {(id) => <ListEditor id={id} fixed={[]} value={asList(data.read_only_folders)}
                onChange={(v) => set(['read_only_folders'], v.length ? v : undefined)}
                placeholder="/home/me/work/shared-lib" pattern={FOLDER_PATH} hint="a folder path" split={false} />}
            </KeyField>
          </div>
        </Sub>
      </Section>

      <Section id="network">
        <div style={GRID}>
          <KeyField label="egress.exfiltration_guard"
            hint={exfiltrationHint(exfiltration)}>
            {(id) => (
              <DefaultSelect id={id} value={String(getPath(data, ['egress', 'exfiltration_guard']) ?? '')}
                onChange={(v) => setEgress('exfiltration_guard', v || undefined)} configValue={exfiltrationDefault} defaultTag="default"
                options={d.exfiltration_levels.map((l) => ({ value: l, label: EXFILTRATION_LABELS[l] }))} />
            )}
          </KeyField>
          <KeyField label="egress.analysis" hint="Always on with auth: bedrock.">
            {bool(['egress', 'analysis'], config.egress.analysis)}
          </KeyField>
        </div>
        <More title={egressMode === 'allowlist' ? 'Allowlist hosts' : 'Allowlist hosts (for sessions started with allowlist)'} open={egressMode === 'allowlist'}>
          <KeyField label="egress.allow" hint="example.com or *.example.com">
            {(id) => <ListEditor id={id} fixed={egressBuiltin} fixedTitle="Built in, for the agents and the editor"
              takeBack={egressBuiltin} struck={(h) => deniedBy(h, egressDeny)}
              onTakeBack={(h) => setEgress('deny', [...egressDeny, h])}
              restorable={() => true} onRestore={(h) => setEgress('deny', egressDeny.filter((x) => !deniedBy(h, [x])))}
              value={asList(getPath(data, ['egress', 'allow']))} onChange={(v) => setEgress('allow', v)}
              placeholder="registry.example.com or *.example.com" pattern={EGRESS_HOST} hint="a host name or *.domain" />}
          </KeyField>
          <KeyField label="egress.deny" hint="Wins over allow.">
            {(id) => <ListEditor id={id} fixed={d.egress_builtin.denied} fixedTitle={BUILTIN_DENY_TITLE} value={egressDeny.filter(shownInDeny)}
              onChange={(v) => setEgress('deny', [...new Set([...egressDeny.filter((h) => !shownInDeny(h)), ...v])])}
              takeBack={d.egress_builtin.denied} takeBackTitle={LIFT_TITLE} struckTitle={LIFTED_TITLE}
              struck={(e) => egressUndeny.includes(e)} onTakeBack={(e) => setEgress('undeny', [...egressUndeny, e])}
              restorable={() => true} onRestore={(e) => setEgress('undeny', egressUndeny.filter((x) => x !== e))}
              placeholder="marketplace.visualstudio.com" pattern={EGRESS_HOST} hint="a host name or *.domain" />}
          </KeyField>
          <KeyField label="egress.upstream" hint="http://HOST:PORT, no password in it.">
            {(id) => <input id={id} style={{ ...s.input, ...s.mono }} value={String(getPath(data, ['egress', 'upstream']) ?? '')}
              placeholder={config.egress.upstream || 'none: direct'} onChange={(e) => setEgress('upstream', e.target.value || undefined)} />}
          </KeyField>
          <KeyField label="egress.upstream_credentials" hint="A file with USER:PASSWORD, chmod 600 (Basic sign-in).">
            {(id) => <input id={id} style={{ ...s.input, ...s.mono }} value={String(getPath(data, ['egress', 'upstream_credentials']) ?? '')}
              placeholder={config.egress.upstream_credentials || 'none: no sign-in'}
              onChange={(e) => setEgress('upstream_credentials', e.target.value || undefined)} />}
          </KeyField>
        </More>
      </Section>

      <Section id="git">
        <div style={GRID}>
          <KeyField label="git.identity.name">{identityField('name', config.git.name)}</KeyField>
          <KeyField label="git.identity.email">{identityField('email', config.git.email, true)}</KeyField>
        </div>
        <KeyField label="git.credentials" hint="Readable in the container: use fine-grained tokens.">
          <GitCredentialsEditor value={(getPath(data, ['git', 'credentials']) as GitCredential[] | undefined) ?? []}
            onChange={(v) => set(['git', 'credentials'], v)} onPending={(p) => store.setBlocker('git.credentials', p)} />
        </KeyField>
        <div style={GRID}>
          <KeyField label="git.push_branches" hint="Globs; never the branch checked out.">
            {(id) => <ListEditor id={id} fixed={[]} value={asList(getPath(data, ['git', 'push_branches']))}
              onChange={(v) => set(['git', 'push_branches'], v.length ? v : undefined)}
              placeholder="agent/*" emptyLabel={`not set here: ${(config.git.push_branches || []).join(', ')}`}
              pattern={BRANCH_GLOB} hint="a branch name or glob" />}
          </KeyField>
        </div>
        <More>
          <KeyField label="git.host_config" hint="Keys that run a command or hand out credentials are refused.">
            {(id) => <ListEditor id={id} fixed={['user.name', 'user.email']} fixedTitle="Always copied with identity: host"
              value={asList(getPath(data, ['git', 'host_config']))} onChange={(v) => set(['git', 'host_config'], v)}
              placeholder="pull.rebase" pattern={GIT_CONFIG_KEY} hint="a git config key, section.name" />}
          </KeyField>
          <KeyField label="git.ssh_key" hint="Readable in the container; tokens are preferred.">
            {text(['git', 'ssh_key'], config.git.ssh_key || 'none', { mono: true })}
          </KeyField>
        </More>
      </Section>

      <Section id="tools">
        <KeyField label="allowed_tools" hint="By the agent's own names or globs (mcp__<server>__<tool>).">
          {(id) => (
            <div>
              <label style={{ ...s.checkbox, fontSize: 13, marginBottom: 6 }}>
                <input type="checkbox" checked={Array.isArray(data.allowed_tools)}
                  onChange={(e) => set(['allowed_tools'], e.target.checked ? [...(config.allowed_tools || STARTER_TOOLS)] : undefined)} />
                Limit the agent's tools
              </label>
              {Array.isArray(data.allowed_tools) && <ListEditor
                id={id}
                fixed={mcpOnly ? [AWS_MCP_TOOLS] : []}
                fixedTitle="Always included with mcp_only"
                value={asList(data.allowed_tools).filter((t) => !mcpOnly || t !== AWS_MCP_TOOLS)}
                onChange={(v) => set(['allowed_tools'], v)}
                placeholder="e.g. Read, Bash, mcp__github__*"
                emptyLabel="none: every tool call is refused"
                pattern={TOOL_NAME}
                hint="a tool name or glob"
              />}
              {!Array.isArray(data.allowed_tools) && Array.isArray(config.allowed_tools) && (
                <div style={s.hint}>Limited by the main configuration: {config.allowed_tools.join(', ') || 'none'}.</div>
              )}
            </div>
          )}
        </KeyField>
      </Section>

      <Section id="canaries">
        <div style={{ ...s.hint, marginTop: 0, marginBottom: 8 }}>
          Experimental. Tripwires that fire on a use, never on a read; a trigger is a critical alert. Off by default.
        </div>
        <Sub title="In each session's container">
          <div style={GRID}>
            <KeyField label="canaries.container.aws" hint="Names of secrets, parameters and a role that do not exist; a call with one is in CloudTrail.">
              {bool(['canaries', 'container', 'aws'], config.canaries?.container.aws ?? false)}
            </KeyField>
            <KeyField label="canaries.container.network" hint="A private host and a fake token; a connection to it is refused and logged.">
              {bool(['canaries', 'container', 'network'], config.canaries?.container.network ?? false)}
            </KeyField>
          </div>
          {(getPath(view, ['canaries', 'container', 'network']) ?? config.canaries?.container.network) === true
            && egressMode !== 'allowlist' && (
            <div style={{ ...s.hint, color: colors.warning }}>
              Network decoys need the allowlist (Network tab): on an open network nothing sees the host used, so
              sessions started with it get none.
            </div>
          )}
        </Sub>
        <Sub title="On this computer">
          {org ? (
            <div style={s.hint}>The host lines follow the main configuration: select it to choose the files.</div>
          ) : (
            <>
              <div style={GRID}>
                <KeyField label="canaries.host.cactus_files" hint="A comment line somewhere in cactus.yaml.">
                  {bool(['canaries', 'host', 'cactus_files'], config.canaries?.host.cactus_files ?? false)}
                </KeyField>
                <KeyField label="canaries.host.user_files" hint="A comment line somewhere in each file you tick; the tools ignore it.">
                  {(id) => {
                    // From the file being edited only: the loaded config is the saved one, so falling back to it
                    // would tick again the files just unticked (the key is dropped once none is left).
                    const files = asList(getPath(data, ['canaries', 'host', 'user_files']));
                    return (
                      <div id={id} role="group" aria-label="canaries.host.user_files">
                        {CANARY_USER_FILES.map((file) => (
                          <label key={file} style={{ ...s.checkbox, fontSize: 13 }}>
                            <input type="checkbox" checked={files.includes(file)}
                              onChange={(e) => {
                                const next = e.target.checked ? [...files, file] : files.filter((f) => f !== file);
                                set(['canaries', 'host', 'user_files'], next.length ? next : undefined);
                              }} />
                            <code style={s.mono}>{file}</code>
                          </label>
                        ))}
                      </div>
                    );
                  }}
                </KeyField>
              </div>
              <HostCanaries unsaved={changedUnder(store, [['canaries', 'host']])} />
            </>
          )}
        </Sub>
      </Section>

      <Section id="monitoring">
        {aws && !monitorOn && <div style={{ ...s.hint, marginTop: 0, marginBottom: 8, color: colors.warning }}>Live monitoring is off: the AWS budget is not checked.</div>}
        {aws && <div style={{ ...s.hint, marginTop: 0, marginBottom: 8, color: colors.warning }}>AWS budget: {AWS_ESTIMATE_WARNING}</div>}
        <div style={GRID}>
          <KeyField label="budget.agent_tokens" hint="The agent's tokens per session. Empty: no budget.">
            {text(['budget', 'agent_tokens'], config.budget.agent_tokens ?? 'none', { type: 'number' })}
          </KeyField>
          <KeyField label="budget.aws_usd" hint="Estimated AWS spend per session, by live monitoring. Empty: no budget.">
            {text(['budget', 'aws_usd'], config.budget.aws_usd ?? 'none', { type: 'number' })}
          </KeyField>
          <KeyField label="budget.enforce">
            {(id) => (
              <DefaultSelect id={id} value={String(getPath(data, ['budget', 'enforce']) ?? '')} configValue={String(org ? config.budget.enforce ?? false : false)}
                defaultTag="default" onChange={(v) => set(['budget', 'enforce'], v === '' ? undefined : v === 'true')}
                options={[{ value: 'false', label: 'Alert me' }, { value: 'true', label: 'Stop and revoke' }]} />
            )}
          </KeyField>
          <KeyField label="budget.pricing_profile" hint="Allowed pricing:GetProducts.">
            {text(['budget', 'pricing_profile'], config.budget.pricing_profile || "the session's profiles", { mono: true })}
          </KeyField>
        </div>
      </Section>

      <Section id="analysis">
        {analysisEngine === 'bedrock' && (
          <div style={GRID}>
            <KeyField label="analysis.profile" hint="With bedrock:InvokeModel.">
              {text(['analysis', 'profile'], config.analysis.profile || 'required', { mono: true })}
            </KeyField>
            <KeyField label="analysis.region">
              {text(['analysis', 'region'], config.analysis.region || 'from profile')}
            </KeyField>
          </div>
        )}
        <Sub title="CloudTrail events">
          <div style={GRID}>
            <KeyField label="Source">
              {(id) => (
                <select id={id} style={s.input} value={athenaOn ? 'athena' : 'lookup'}
                  onChange={(e) => set(['logging_account', 'athena', 'enabled'], e.target.value === 'athena' ? true : (la.athena.enabled ? false : undefined))}>
                  <option value="lookup">LookupEvents in each account, with your profiles</option>
                  <option value="athena">Athena on the organization trail</option>
                </select>
              )}
            </KeyField>
            {athenaOn && <>
              <KeyField label="logging_account.profile">{text(['logging_account', 'profile'], la.profile || 'required', { mono: true })}</KeyField>
              <KeyField label="logging_account.region">{text(['logging_account', 'region'], la.region || 'from profile')}</KeyField>
            </>}
          </div>
          {athenaOn && (
            <More title="Athena table and workgroup (written by cactus setup)">
              <div style={GRID}>
                <KeyField label="athena.database">{text(['logging_account', 'athena', 'database'], la.athena.database, { mono: true })}</KeyField>
                <KeyField label="athena.table">{text(['logging_account', 'athena', 'table'], la.athena.table, { mono: true })}</KeyField>
                <KeyField label="athena.workgroup">{text(['logging_account', 'athena', 'workgroup'], la.athena.workgroup, { mono: true })}</KeyField>
                <KeyField label="athena.output_location" hint="Empty: the workgroup's.">{text(['logging_account', 'athena', 'output_location'], la.athena.output_location || "the workgroup's", { mono: true })}</KeyField>
                <KeyField label="athena.timeout_seconds">{text(['logging_account', 'athena', 'timeout_seconds'], la.athena.timeout_seconds, { type: 'number' })}</KeyField>
                <KeyField label="athena.organization_id">{text(['logging_account', 'athena', 'organization_id'], la.athena.organization_id || 'o-…', { mono: true })}</KeyField>
                <KeyField label="athena.cloudtrail_bucket">{text(['logging_account', 'athena', 'cloudtrail_bucket'], la.athena.cloudtrail_bucket || '', { mono: true })}</KeyField>
                <KeyField label="athena.cloudtrail_prefix">{text(['logging_account', 'athena', 'cloudtrail_prefix'], la.athena.cloudtrail_prefix || 'none', { mono: true })}</KeyField>
              </div>
            </More>
          )}
        </Sub>
      </Section>

      <Section id="remote">
        <div style={{ ...s.hint, marginTop: 0, marginBottom: 8 }}>
          Experimental. Your folder and AWS access go to that account and region.
        </div>
        {config.remote.profile && (
          <div style={{ ...s.row, flexWrap: 'wrap', marginBottom: 12 }}>
            <RemoteSetup onNetwork={onRemoteNetwork} />
            <RemoteCleanup />
          </div>
        )}
        <div style={GRID}>
          <KeyField label="remote.profile" hint="A sandbox account. Empty: off.">
            {text(['remote', 'profile'], config.remote.profile || 'off', { mono: true })}
          </KeyField>
          <KeyField label="remote.subnet" hint="With a NAT gateway (or a public subnet). Empty: Set up's.">
            {text(['remote', 'subnet'], config.remote.subnet || 'subnet-…', { mono: true })}
          </KeyField>
          <KeyField label="remote.mobile_signin" hint="Renews your credentials on the instance from the companion (Mobile).">
            {bool(['remote', 'mobile_signin'], config.remote.mobile_signin)}
          </KeyField>
        </div>
        {!remoteBar && <Sub title="Each session">
          <div style={GRID}>
            <KeyField label="remote.idle_minutes" hint="After a turn you did not answer.">
              {text(['remote', 'idle_minutes'], config.remote.idle_minutes, { type: 'number' })}
            </KeyField>
            <KeyField label="remote.done_minutes" hint="After the agent said the task is done.">
              {text(['remote', 'done_minutes'], config.remote.done_minutes, { type: 'number' })}
            </KeyField>
            <KeyField label="remote.max_hours">
              {text(['remote', 'max_hours'], config.remote.max_hours, { type: 'number' })}
            </KeyField>
            <KeyField label="remote.agent_permissions" hint="Codex cannot be held to file edits.">
              {(id) => (
                <DefaultSelect id={id} value={String(getPath(data, ['remote', 'agent_permissions']) ?? '')}
                  onChange={(v) => set(['remote', 'agent_permissions'], v || undefined)}
                  configValue={config.remote.agent_permissions ?? ((getPath(data, ['channel', 'type']) ?? config.channel.type) && !nativeCli ? 'ask' : 'edits')}
                  defaultTag="default" options={REMOTE_PERMISSIONS} />
              )}
            </KeyField>
            <KeyField label="remote.git_history" hint="The branch's history goes, the agent's commits come back. Off: files only.">
              {bool(['remote', 'git_history'], config.remote.git_history)}
            </KeyField>
          </div>
        </Sub>}
        <More>
          <div style={GRID}>
            {!remoteBar && <>
              <KeyField label="remote.region" hint="Empty: the profile's.">
                {text(['remote', 'region'], config.remote.region || "the profile's", { mono: true })}
              </KeyField>
              <KeyField label="remote.instance_type">
                {text(['remote', 'instance_type'], config.remote.instance_type, { mono: true })}
              </KeyField>
              <KeyField label="remote.spot" hint="Cheaper; an interruption stops the instance.">
                {bool(['remote', 'spot'], config.remote.spot)}
              </KeyField>
            </>}
            <KeyField label="remote.security_group" hint="Empty: made at the first start.">
              {text(['remote', 'security_group'], config.remote.security_group || 'made by cactus', { mono: true })}
            </KeyField>
            <KeyField label="remote.public_subnet" hint="The instance gets a public address.">
              {bool(['remote', 'public_subnet'], config.remote.public_subnet)}
            </KeyField>
            <KeyField label="remote.volume_gb">
              {text(['remote', 'volume_gb'], config.remote.volume_gb, { type: 'number' })}
            </KeyField>
            <KeyField label="remote.end_with_credentials" hint="Off: the agent goes on without AWS.">
              {bool(['remote', 'end_with_credentials'], config.remote.end_with_credentials)}
            </KeyField>
            <KeyField label="remote.disk_key" hint="cactus, account, or a KMS key's ARN or alias.">
              {text(['remote', 'disk_key'], config.remote.disk_key, { mono: true })}
            </KeyField>
            <KeyField label="remote.folders">
              {text(['remote', 'folders'], config.remote.folders || '~/cactus-remote', { mono: true })}
            </KeyField>
          </div>
        </More>
      </Section>

      <Section id="templates">
        <TemplatesEditor value={asRecord(getPath(data, ['remote', 'templates'])) as Record<string, RemoteTemplate>}
          onChange={(v) => set(['remote', 'templates'], v)}
          defaultName={(getPath(data, ['remote', 'template']) as string | undefined) ?? null}
          onDefault={(name) => set(['remote', 'template'], name ?? undefined)} />
      </Section>

      <Section id="channel">
        <div style={GRID}>
          <KeyField label="channel.type" hint="Empty: no channel.">
            {(id) => (
              <DefaultSelect id={id} value={String(getPath(data, ['channel', 'type']) ?? '')}
                onChange={(v) => set(['channel', 'type'], v || undefined)} configValue={null}
                configLabel="none" defaultTag="default" options={d.channel_types} />
            )}
          </KeyField>
          <KeyField label="channel.totp" hint="For high-risk requests.">
            {bool(['channel', 'totp'], config.channel.totp ?? !!config.channel.authenticator)}
          </KeyField>
          {!mobileBar && <>
            <KeyField label="channel.notify" hint="A chat for each local session: answer its requests there too.">
              {bool(['channel', 'notify'], config.channel.notify ?? false)}
            </KeyField>
            <KeyField label="channel.commands" hint="Read while cactus-ui runs.">
              {bool(['channel', 'commands'], config.channel.commands ?? false)}
            </KeyField>
            <KeyField label="channel.agent_replies" hint="Off: only that the turn ended.">
              {bool(['channel', 'agent_replies'], config.channel.agent_replies)}
            </KeyField>
            <KeyField label="channel.voice">
              {bool(['channel', 'voice'], config.channel.voice)}
            </KeyField>
            <KeyField label="channel.voice_languages" hint="The languages you speak (it, en). Empty: any.">
              {text(['channel', 'voice_languages'], 'it, en', { mono: true })}
            </KeyField>
          </>}
        </div>
      </Section>

      <Section id="resume">
        <div style={GRID}>
          <KeyField label="resume.local">
            {atLimit(['resume', 'local'], config.resume?.local ?? false)}
          </KeyField>
          <KeyField label="resume.permissions">
            {(id) => (
              <DefaultSelect id={id} value={String(getPath(data, ['resume', 'permissions']) ?? '')}
                onChange={(v) => set(['resume', 'permissions'], v || undefined)} configValue="edits" defaultTag="default"
                options={[{ value: 'edits', label: 'File edits' }, { value: 'all', label: 'Every tool' }]} />
            )}
          </KeyField>
        </div>
        <KeyField label="resume.message">
          {(id) => <textarea id={id} style={{ ...s.input, minHeight: 60, resize: 'vertical' }}
            value={String(getPath(data, ['resume', 'message']) ?? '')}
            placeholder="Your usage limit has reset. Carry on with the task where you left off; if it is already done, say so briefly."
            onChange={(e) => set(['resume', 'message'], e.target.value || undefined)} />}
        </KeyField>
      </Section>

      <Section id="resume-remote">
        <div style={GRID}>
          <KeyField label="resume.remote">
            {atLimit(['resume', 'remote'], config.resume?.remote ?? true)}
          </KeyField>
        </div>
      </Section>

      <Section id="advanced">
        <div style={GRID}>
          {!org && (
            <KeyField label="orgs_dir" hint="A shared folder shares them with a team.">
              {text(['orgs_dir'], config.orgs_dir || d.orgs_dir, { mono: true })}
            </KeyField>
          )}
          <KeyField label="assistant" hint="Sends no session data.">
            {bool(['assistant'], config.assistant)}
          </KeyField>
          <KeyField label="assistant_model" hint="Claude, in the analysis sandbox; sonnet is slower, more thorough.">
            {text(['assistant_model'], config.assistant_model || 'haiku', { mono: true })}
          </KeyField>
          <KeyField label="assistant_code" hint="Reads Cactus's own source too, never yours.">
            {bool(['assistant_code'], config.assistant_code ?? true)}
          </KeyField>
          <KeyField label="update_check" hint="Once a day, from GitHub.">
            {bool(['update_check'], config.update_check)}
          </KeyField>
          <KeyField label="cleanup.auto" hint="When a session ends and no other runs; records and folders stay.">
            {bool(['cleanup', 'auto'], config.cleanup?.auto ?? true)}
          </KeyField>
          <KeyField label="cleanup.images_days" hint="Work images no session built or used; 0 keeps them.">
            {text(['cleanup', 'images_days'], config.cleanup?.images_days ?? 30, { type: 'number' })}
          </KeyField>
          <KeyField label="debug_renewal_seconds" hint="Testing only.">
            {text(['debug_renewal_seconds'], config.debug_renewal_seconds ?? 'default (1200)', { type: 'number' })}
          </KeyField>
        </div>
      </Section>
    </Shown.Provider>
  );
}

/** What remote.agent_permissions offers, in the form and in the Remote page's bar. */
export const REMOTE_PERMISSIONS = [
  { value: 'ask', label: 'Ask on your mobile device' },
  { value: 'edits', label: 'File edits only' },
  { value: 'all', label: 'Every tool' },
];

/**
 * Save and Discard, with what is not saved yet, in reach at the bottom of the
 * window; and what the last save said.
 */
export function ConfigSaveBar({ sections }: { sections?: SectionId[] }) {
  const store = useConfig();
  if (!store.config) return null;
  const here = (sections ?? []).filter((id) => changedUnder(store, SECTIONS[id].paths)).map((id) => SECTIONS[id].title);
  const elsewhere = (Object.keys(SECTIONS) as SectionId[])
    .filter((id) => !(sections ?? []).includes(id) && changedUnder(store, SECTIONS[id].paths));
  return (
    <>
      {store.error && <div style={s.error}>{store.error}</div>}
      {store.saved && <div style={s.success}>{store.saved}</div>}
      {store.dirty && (
        <div style={styles.saveBar} role="region" aria-label="Save the configuration">
          <span style={{ ...s.row, flexWrap: 'wrap', gap: 8, fontSize: 13, minWidth: 0 }}>
            <span aria-hidden style={styles.dirtyDot} />
            {`Unsaved changes${here.length ? ` in ${here.join(', ')}` : ''}`}
            {elsewhere.map((id) => (
              <a key={id} href={SECTIONS[id].page} style={{ color: colors.primary }}>{SECTIONS[id].title}</a>
            ))}
          </span>
          <div style={s.row}>
            <Button onClick={store.discard} disabled={store.saving}>Discard</Button>
            <Button kind="primary" onClick={() => void store.save()} disabled={store.saving}>{store.saving ? 'Saving…' : 'Save'}</Button>
          </div>
        </div>
      )}
    </>
  );
}

// Fields side by side while there is room, one per row in a narrow window.
const GRID: CSSProperties = { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: '0 16px' };

/** One settings card: its title, a link to the guide that explains it, an unsaved mark. */
function Section({ id, children }: { id: SectionId; children: ReactNode }) {
  const shown = useContext(Shown);
  const store = useConfig();
  if (!shown.has(id)) return null;
  const { title, doc, paths } = SECTIONS[id];
  const changed = changedUnder(store, paths);
  return (
    <section id={`settings-${id}`} aria-label={title} style={{ ...s.card, padding: '20px 22px' }}>
      <div style={{ ...s.row, justifyContent: 'space-between', alignItems: 'baseline', marginBottom: 6 }}>
        <h3 style={{ ...s.h3, fontSize: 17, ...s.row }}>
          {title}
          {changed && <span style={styles.dirtyDot} aria-label="unsaved changes" />}
        </h3>
        <a href={`#/docs/${doc}`} style={{ fontSize: 13, fontWeight: 550, color: colors.primary, textDecoration: 'none' }}>Guide →</a>
      </div>
      {children}
    </section>
  );
}

/** The less used settings of a section, folded away (open to start with when `open`). */
function More({ title = 'More', open, children }: { title?: string; open?: boolean; children: ReactNode }) {
  return (
    <details open={open} style={{ marginTop: 4 }}>
      <summary style={{ cursor: 'pointer', fontSize: 13, fontWeight: 600, color: colors.muted, margin: '4px 0 10px' }}>{title}</summary>
      {children}
    </details>
  );
}

/** A group of related fields inside a section, under a small heading. */
function Sub({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div style={{ marginTop: 8 }}>
      <div style={{ fontSize: 13, fontWeight: 600, margin: '0 0 8px', paddingBottom: 4, borderBottom: `1px solid ${colors.border}` }}>{title}</div>
      {children}
    </div>
  );
}

/** The file's git.identity as the select's value: host, none, or set (a {name, email} mapping). */
export function gitIdentity(git: unknown, effective: string): string {
  const identity = asRecord(git).identity;
  if (identity === undefined) return effective;
  if (identity === null || identity === false) return 'none';
  return typeof identity === 'string' ? identity : 'set';
}

/**
 * true / false, nothing else: a key the file does not set shows the value that
 * applies (the main config's for an organization, else the built-in default).
 */
function BoolSelect({ id, value, effective, onChange }: { id: string; value: boolean | undefined; effective: boolean; onChange: (v: boolean) => void }) {
  return (
    <select id={id} style={s.input} value={String(value ?? effective)} onChange={(e) => onChange(e.target.value === 'true')}>
      <option value="true">true</option>
      <option value="false">false</option>
    </select>
  );
}

function SpecEditor({ value, placeholderManaged, onChange }: { value: PolicySpec; placeholderManaged?: string; onChange: (v: PolicySpec) => void }) {
  const id = useId();
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
      <div>
        <label htmlFor={`${id}managed`} style={s.label}>named policies (one per line, all apply)</label>
        <textarea id={`${id}managed`} style={{ ...s.input, ...s.mono, minHeight: 60 }} value={value.managed.join('\n')} placeholder={placeholderManaged || 'readonly'} onChange={(e) => onChange({ ...value, managed: parseList(e.target.value) })} />
        <div style={s.hint}>
          Together, not one of them: scoped credentials copy every policy&apos;s statements into one 2,048-character
          layer with the grants; a cactus role takes up to 10 by ARN. <code style={s.mono}>readonly</code> is
          Cactus&apos;s own compact read-only, the default.
        </div>
      </div>
      <div>
        <label htmlFor={`${id}inline`} style={s.label}>inline (JSON policy file)</label>
        <InlinePolicyInput id={`${id}inline`} value={value.inline || ''} onChange={(v) => onChange({ ...value, inline: v || null })} title="Inline policy file" />
      </div>
    </div>
  );
}

const styles: Record<string, CSSProperties> = {
  dirtyDot: { width: 8, height: 8, flexShrink: 0, borderRadius: 999, backgroundColor: colors.warning, display: 'inline-block' },
  saveBar: {
    position: 'sticky', bottom: 12, zIndex: 5, display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between',
    gap: 12, marginTop: 12, padding: '10px 16px', borderRadius: 12, border: `1px solid ${colors.borderStrong}`,
    backgroundColor: colors.surfaceRaised, boxShadow: colors.shadowRaised,
  },
};

/** A page's Configure tab: its sections, then the save bar. */
export function ConfigureTab({ sections }: { sections: SectionId[] }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <ConfigSections sections={sections} />
      <ConfigSaveBar sections={sections} />
    </div>
  );
}

/** Before the file is read: why it cannot be, with the way to fix it as text. */
export function ConfigLoading() {
  const { error } = useConfig();
  if (!error) return <div style={s.empty}>Loading configuration…</div>;
  return (
    <div style={s.error}>
      {error}. Fix it in <a href="#/settings/yaml" style={{ color: 'inherit', fontWeight: 600 }}>Settings › Raw YAML</a>.
    </div>
  );
}
