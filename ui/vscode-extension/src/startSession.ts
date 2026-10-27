/**
 * "Start New Session": a two-step wizard over the options of `cactus start`.
 *
 * 1. Host profiles (-p): a multi-select over ~/.aws; a glob typed in the
 *    filter box (dev-*) is offered as a pattern entry.
 * 2. Session policy (-p PROFILE=POLICY): the choices of the Web UI (from
 *    config, ReadOnlyAccess, PowerUserAccess, custom names/ARNs), for every
 *    selected profile or one by one.
 * Then "Start" (workspace: the open folder, everything else from the config)
 * or "Customize…" (workspace, --git clone=, -r, --region, -a, --agent (one or
 * both), --ide (the editor, how it attaches, or none), --policy-file, -c).
 */

import * as vscode from 'vscode';
import { ApiClient } from './api';
import { toServerPath, workspaceName } from './paths';
import type { ConfigInfo, StartSessionOptions } from './types';

type PolicyChoice = { label: string; description?: string; value: string | null | 'custom' | 'each' };

const POLICY_CHOICES: PolicyChoice[] = [
  { label: "Each profile's policy (config default)", description: 'what the config maps to each profile', value: null },
  { label: 'ReadOnlyAccess', value: 'readonly' },
  { label: 'PowerUserAccess', value: 'poweruser' },
  { label: 'Custom…', description: 'managed policy names or ARNs (several: comma separated)', value: 'custom' },
];

interface ProfileItem extends vscode.QuickPickItem {
  pattern?: boolean;
  noAws?: boolean;
}

/** `-p none`: the sandbox without any credentials, offered first in the profile list. */
const NO_AWS_ITEM: ProfileItem = {
  label: '$(circle-slash) No AWS access',
  description: '-p none: no role assumed; ~/.aws holds at most the agent\'s own Bedrock profile',
  noAws: true,
  alwaysShow: true,
};
/** What pickProfiles resolves with when "No AWS access" was chosen. */
export const NO_AWS = '--no-aws';

const GLOB_RE = /[*?[]/;

/**
 * Profiles to include (`-p`): host profiles from ~/.aws, plus any glob typed
 * in the filter box. Empty: the config's profiles. Undefined: cancelled.
 */
function pickProfiles(hostProfiles: Array<{ name: string; region?: string | null }>, config: ConfigInfo | undefined): Promise<string[] | undefined> {
  const base: ProfileItem[] = hostProfiles.map((p) => ({
    label: p.name,
    description: p.region || undefined,
    picked: config?.profiles.includes(p.name),
  }));
  const configProfiles = config?.profiles.join(', ') || 'default';

  return new Promise((resolve) => {
    const qp = vscode.window.createQuickPick<ProfileItem>();
    qp.title = 'Start session (1/2): AWS profiles';
    qp.placeholder = `Host profiles to include; type a glob (dev-*) to add a pattern. None: the config's (${configProfiles})`;
    qp.canSelectMany = true;
    qp.matchOnDescription = false;
    qp.items = [NO_AWS_ITEM, ...base];
    qp.selectedItems = base.filter((i) => i.picked);

    const patterns: ProfileItem[] = []; // globs the user ticked
    let pending: ProfileItem | undefined; // the glob in the filter box, not ticked yet
    let updating = false;
    const refresh = () => {
      updating = true;
      const selected = new Set(qp.selectedItems);
      qp.items = [NO_AWS_ITEM, ...patterns, ...(pending ? [pending] : []), ...base];
      qp.selectedItems = qp.items.filter((i) => selected.has(i));
      updating = false;
    };

    qp.onDidChangeValue((v) => {
      const value = v.trim();
      const isNew = GLOB_RE.test(value) && !patterns.some((p) => p.label === value);
      pending = isNew ? { label: value, description: 'pattern: every host profile matching it', pattern: true, alwaysShow: true } : undefined;
      refresh();
    });
    qp.onDidChangeSelection((sel) => {
      if (updating || !pending || !sel.includes(pending)) {
        return;
      }
      patterns.push(pending);
      pending = undefined;
      qp.value = '';
      refresh();
    });
    qp.onDidAccept(() => {
      const chosen = [...qp.selectedItems];
      // A glob still in the box on Enter is meant too
      if (pending && !chosen.includes(pending)) {
        chosen.push(pending);
      }
      // "No AWS access" ticked: that is the whole answer, whatever else is ticked
      resolve(chosen.some((i) => i.noAws) ? [NO_AWS] : chosen.map((i) => i.label));
      qp.hide();
    });
    qp.onDidHide(() => {
      resolve(undefined);
      qp.dispose();
    });
    qp.show();
  });
}

/** `-p PROFILE[=POLICY]` entries for `profiles` under one policy choice; undefined: cancelled. */
async function withPolicy(profiles: string[], policy: PolicyChoice): Promise<string[] | undefined> {
  if (policy.value === null) {
    return profiles;
  }
  if (policy.value === 'custom') {
    const custom = await vscode.window.showInputBox({
      title: `Managed policies for ${profiles.join(', ')}`,
      prompt: 'Names or ARNs, comma separated',
      placeHolder: 'ReadOnlyAccess, arn:aws:iam::123456789012:policy/Mine',
    });
    if (custom === undefined) {
      return undefined;
    }
    const refs = custom.split(',').map((x) => x.trim()).filter(Boolean);
    if (refs.length === 0) {
      return profiles;
    }
    return profiles.flatMap((p) => refs.map((ref) => `${p}=${ref}`));
  }
  return profiles.map((p) => `${p}=${policy.value}`);
}

/** Step 2: the session policy, one for all the profiles or each its own. Undefined: cancelled. */
async function pickPermissions(profiles: string[]): Promise<string[] | undefined> {
  if (profiles.length === 0) {
    return [];
  }
  const choices: PolicyChoice[] = [...POLICY_CHOICES];
  if (profiles.length > 1) {
    choices.push({ label: 'Per profile…', description: 'choose a policy for each profile', value: 'each' });
  }
  const policy = await vscode.window.showQuickPick(choices, {
    title: `Start session (2/2): session policy for ${profiles.join(', ')}`,
    placeHolder: '-p PROFILE=POLICY',
  });
  if (!policy) {
    return undefined;
  }
  if (policy.value !== 'each') {
    return withPolicy(profiles, policy);
  }
  const permissions: string[] = [];
  for (const p of profiles) {
    const one = await vscode.window.showQuickPick(POLICY_CHOICES, { title: `Session policy for ${p}`, placeHolder: '-p PROFILE=POLICY' });
    if (!one) {
      return undefined;
    }
    const entries = await withPolicy([p], one);
    if (!entries) {
      return undefined;
    }
    permissions.push(...entries);
  }
  return permissions;
}

export async function startSessionWizard(api: ApiClient): Promise<StartSessionOptions | undefined> {
  const [config, hostProfiles, recent, health] = await Promise.all([
    api.getConfig().catch(() => undefined),
    api.getAwsProfiles().catch(() => []),
    api.getRecentWorkspaces().catch(() => []),
    api.checkHealth().catch(() => undefined),
  ]);
  // Paths picked in this VS Code, as the server sees them
  const serverPath = (p: string) => toServerPath(p, health?.platform);
  const currentFolderUri = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  const currentFolder = currentFolderUri && serverPath(currentFolderUri);

  const profiles = await pickProfiles(hostProfiles, config);
  if (profiles === undefined) {
    return undefined;
  }
  const noAws = profiles.length === 1 && profiles[0] === NO_AWS;
  const permissions = noAws ? [] : await pickPermissions(profiles);
  if (permissions === undefined) {
    return undefined;
  }

  const options: StartSessionOptions = {
    workspace: currentFolder || '',
    permissions,
    no_aws: noAws,
    policy_files: [],
    roles: [],
    region: null,
    ask_access: null,
    launch_ide: true,
    create_workspace: false,
    config_path: null,
  };

  const finalPick = await vscode.window.showQuickPick(
    [
      { label: '$(play) Start', description: currentFolder ? `workspace: ${currentFolder}` : 'choose the workspace folder', value: 'start' },
      { label: '$(settings-gear) Customize…', description: 'workspace, clone mode, role, region, permission requests, agent, editor, policy file, config file', value: 'custom' },
    ],
    { title: 'Start session', placeHolder: describeOptions(options) }
  );
  if (!finalPick) {
    return undefined;
  }

  if (finalPick.value === 'start') {
    if (!options.workspace) {
      const picked = await vscode.window.showOpenDialog({ canSelectFolders: true, canSelectFiles: false, canSelectMany: false, openLabel: 'Use as workspace' });
      if (!picked?.[0]) {
        return undefined;
      }
      options.workspace = serverPath(picked[0].fsPath);
    }
    return options;
  }

  // --- Customize ---

  // Workspace
  const workspaceItems: vscode.QuickPickItem[] = [];
  if (currentFolder) {
    workspaceItems.push({ label: '$(folder-active) Current folder', description: currentFolder });
  }
  workspaceItems.push({ label: '$(folder-opened) Choose a folder…', description: 'file dialog' });
  workspaceItems.push({ label: '$(edit) Type a path…', description: 'an absolute path; a missing directory is created' });
  for (const ws of recent.filter((w) => w !== currentFolder)) {
    workspaceItems.push({ label: `$(history) ${workspaceName(ws) || ws}`, description: ws });
  }
  const wsPick = await vscode.window.showQuickPick(workspaceItems, { title: 'Customize (1/8): workspace', placeHolder: 'Workspace directory' });
  if (!wsPick) {
    return undefined;
  }
  let workspace: string | undefined;
  if (wsPick.label.includes('Choose a folder')) {
    const picked = await vscode.window.showOpenDialog({ canSelectFolders: true, canSelectFiles: false, canSelectMany: false, openLabel: 'Use as workspace' });
    workspace = picked?.[0] && serverPath(picked[0].fsPath);
  } else if (wsPick.label.includes('Type a path')) {
    workspace = await vscode.window.showInputBox({ title: 'Workspace path', prompt: 'Absolute path of the workspace directory', value: currentFolder });
    options.create_workspace = true;
  } else {
    workspace = wsPick.description;
  }
  if (!workspace) {
    return undefined;
  }
  options.workspace = workspace;

  // Where the agent works: the workspace itself, or a copy (git.clone)
  const clonePick = await vscode.window.showQuickPick(
    // The config's choice once, as "(config default)": picking it keeps the config's (null).
    [
      { label: 'In the workspace', description: 'the container edits the folder itself', value: false },
      { label: 'On a copy (clone mode)', description: 'a copy of the repository; its branches come back only when you approve them', value: true },
    ].map((o) => (o.value === (config?.git?.clone ?? false) ? { ...o, label: `${o.label} (config default)`, value: null } : o)),
    { title: 'Customize (2/8): where the agent works (--git clone=)' }
  );
  if (!clonePick) {
    return undefined;
  }
  options.git_clone = clonePick.value;

  // Role
  const role = await vscode.window.showInputBox({
    title: 'Customize (3/8): IAM role (-r)',
    prompt: ROLE_PROMPT(config?.role_name),
    placeHolder: config?.role_name || 'CactusAgentRole',
  });
  if (role === undefined) {
    return undefined;
  }
  setRole(options, role);

  // Region
  const region = await vscode.window.showInputBox({
    title: 'Customize (4/8): region (--region)',
    prompt: "Empty keeps the config's or the profile's own region",
    placeHolder: config?.region || 'from profile',
  });
  if (region === undefined) {
    return undefined;
  }
  options.region = region.trim() || null;

  // Permission requests
  const askPick = await vscode.window.showQuickPick(
    // The config's choice once, as "(config default)": picking it keeps the config's (null).
    [
      { label: 'On', description: "the agent's managed instructions and cactus-perm: it can ask for extra AWS access", value: true },
      { label: 'Off', description: 'neither is mounted', value: false },
    ].map((o) => (o.value === (config?.ask_access ?? true) ? { ...o, label: `${o.label} (config default)`, value: null } : o)),
    { title: 'Customize (5/8): permission requests (-a)' }
  );
  if (!askPick) {
    return undefined;
  }
  options.ask_access = askPick.value;

  // Agents and editor
  const choice = await pickAgentAndEditor(config, 'Customize (6/8)', 'Customize (7/8)');
  if (!choice) {
    return undefined;
  }
  options.agent = choice.agent;
  options.ide = choice.ide;
  options.attach = choice.attach;

  // IDE + files
  const idePick = await vscode.window.showQuickPick(
    [
      { label: '$(play) Open the editor on the container', value: 'ide' },
      { label: '$(terminal) Do not open the editor (--ide none)', value: 'no-ide' },
      { label: '$(file) Also pick an inline policy file / config file…', value: 'files' },
    ],
    { title: 'Customize (8/8): the editor window' }
  );
  if (!idePick) {
    return undefined;
  }
  options.launch_ide = idePick.value !== 'no-ide';
  if (idePick.value === 'files') {
    const inline = await vscode.window.showOpenDialog({ canSelectFiles: true, canSelectMany: false, openLabel: 'Use as inline policy', title: 'Inline policy file (--policy-file), or cancel for none', filters: { JSON: ['json'] } });
    if (inline?.[0]) {
      const scope = await vscode.window.showQuickPick(
        [{ label: 'Every profile' }, ...profiles.map((p) => ({ label: p }))],
        { title: 'Apply the inline policy to' }
      );
      if (scope === undefined) {
        return undefined;
      }
      const inlinePath = serverPath(inline[0].fsPath);
      options.policy_files = [scope.label === 'Every profile' ? inlinePath : `${scope.label}=${inlinePath}`];
    }
    const cfg = await vscode.window.showOpenDialog({ canSelectFiles: true, canSelectMany: false, openLabel: 'Use as config (-c)', title: 'Config file (-c), or cancel for the default', filters: { YAML: ['yaml', 'yml'] } });
    options.config_path = (cfg?.[0] && serverPath(cfg[0].fsPath)) || null;
    const ide = await vscode.window.showQuickPick(
      [{ label: 'Open the editor on the container', value: true }, { label: 'Do not open the editor (--ide none)', value: false }],
      { title: 'The editor window' }
    );
    if (!ide) {
      return undefined;
    }
    options.launch_ide = ide.value;
  }

  return options;
}

// Used when the server does not list them (an older one); its config route is the source otherwise.
const AGENTS = [
  { value: 'claude-code', label: 'Claude Code', experimental: false },
  { value: 'codex', label: 'Codex', experimental: true },
];
const EDITORS: { value: string; label: string; attach: string; experimental: boolean;
  attaches: { value: string; forwards?: string[] }[] }[] = [
  { value: 'vscode', label: 'VS Code', attach: 'ssh', experimental: false,
    attaches: [{ value: 'ssh' }, { value: 'dev-container', forwards: ['ssh-agent', 'git', 'docker'] }] },
  { value: 'cursor', label: 'Cursor', attach: 'ssh', experimental: true,
    attaches: [{ value: 'ssh' }, { value: 'dev-container', forwards: ['ssh-agent'] }] },
  { value: 'kiro', label: 'Kiro', attach: 'ssh', experimental: true, attaches: [{ value: 'ssh' }] },
];
const FORWARDED: Record<string, string> = { 'ssh-agent': 'your SSH agent', git: 'git credentials', docker: 'Docker credentials' };

/** The agents a start option names: one, a list, or none (the config's). */
export function agentList(agent: string | string[] | null | undefined): string[] {
  if (!agent) return [];
  return (Array.isArray(agent) ? agent : agent.split(',')).map((a) => a.trim()).filter(Boolean);
}

/**
 * --agent (one or both, a multi-select), --ide and, for an editor that can
 * attach both ways, --ide NAME,attach=WAY; null keeps the config's. undefined when cancelled.
 */
async function pickAgentAndEditor(
  config: ConfigInfo | undefined, agentStep: string, editorStep: string, current?: StartSessionOptions,
): Promise<{ agent: string | string[] | null; ide: string | null; attach: string | null } | undefined> {
  const agents = config?.defaults?.agents?.length ? config.defaults.agents : AGENTS;
  const editors = config?.defaults?.ides?.length ? config.defaults.ides : EDITORS;
  const configAgents = config?.agents?.length ? config.agents : [config?.agent || 'claude-code'];
  const ticked = agentList(current?.agent).length ? agentList(current?.agent) : configAgents;
  const agentPicks = await vscode.window.showQuickPick(
    [...agents.map((a) => ({
      label: a.label,
      description: [configAgents.includes(a.value) ? 'from config' : '', a.experimental ? 'experimental' : ''].filter(Boolean).join(' · '),
      picked: ticked.includes(a.value),
      value: a.value,
    })),
    { label: 'None: the editor\'s own AI', description: 'Cursor, Kiro: no agent installed; the rules and the journal\'s hooks go to the editor\'s AI',
      picked: current?.agent === 'none', value: 'none' }],
    { title: `${agentStep}: coding agents (--agent)`, canPickMany: true,
      placeHolder: 'Tick one or both; none ticked keeps the default (the config\'s; with Cursor and Kiro, none). The first ticked is the primary one.' }
  );
  if (!agentPicks) {
    return undefined;
  }
  const names = agentPicks.map((p) => p.value);
  const agent = names.includes('none') ? 'none'
    : names.length === 0 || names.join(',') === configAgents.join(',') ? null
    : names.length === 1 ? names[0] : names;
  const name = (value?: string | null) => editors.find((e) => e.value === value)?.label || value;
  const ide = await vscode.window.showQuickPick(
    editors.map((e) => ({
      label: e.value === (config?.ide || 'vscode') ? `${e.label} (config default)` : e.label,
      description: e.experimental ? 'experimental' : '',
      // The config's editor keeps the config's (null), as the Web UI's form does.
      value: e.value === (config?.ide || 'vscode') ? null : e.value as string | null,
    })),
    { title: `${editorStep}: editor (--ide)`, placeHolder: current?.ide ? `Currently: ${name(current.ide)}` : undefined }
  );
  if (!ide) {
    return undefined;
  }
  const chosen = editors.find((e) => e.value === (ide.value || config?.ide || 'vscode'));
  const ways = chosen?.attaches || [{ value: 'ssh' }];
  if (ways.length < 2) {
    return { agent, ide: ide.value, attach: null };  // Kiro: SSH only
  }
  const configAttach = config?.attach || 'ssh';
  const attach = await vscode.window.showQuickPick(
    ways.map((w) => ({
      label: `${w.value === 'ssh' ? 'SSH' : 'Dev Containers'}${w.value === configAttach ? ' (config default)' : ''}`,
      description: w.value === 'ssh' ? 'through docker exec: nothing of this computer\'s is forwarded'
        : `forwards ${(w.forwards || ['ssh-agent']).map((f) => FORWARDED[f] || f).join(', ')} into the container; no setting turns it off`,
      value: w.value === configAttach ? null : w.value as string | null,
    })),
    { title: `${editorStep}: attach with (--ide …,attach=)`, placeHolder: current?.attach ? `Currently: ${current.attach}` : undefined }
  );
  if (!attach) {
    return undefined;
  }
  return { agent, ide: ide.value, attach: attach.value };
}

/** The role step's prompt: a role for every profile, or -n for each profile's own (one profile's: PROFILE:ROLE or PROFILE/n with its profile). */
function ROLE_PROMPT(roleName: string | undefined): string {
  return `Role name assumed in every account; empty keeps the config's (${roleName || 'CactusAgentRole'}). `
    + "-n: each profile's own role (its role_arn), no cactus role: not recommended, not for SSO profiles. "
    + "-n direct: each profile's own credentials, no session policy, requests or revocation: discouraged.";
}

/** The answer to the role step: -n, -n direct, a role name, or nothing (the config's). */
function setRole(options: StartSessionOptions, answer: string): void {
  const value = answer.trim().replace(/\s+/g, ' ');
  options.no_role = value === '-n' ? true : value === '-n direct' ? 'direct' : null;
  options.roles = value && !value.startsWith('-n') ? [value] : [];
}

/** The equivalent terminal command, shown while starting: the options this wizard sets, in the order cactus start -h lists them. */
export function describeOptions(o: StartSessionOptions): string {
  const parts = ['cactus start'];
  if (o.no_aws) parts.push('-p', 'none');
  else for (const p of o.permissions || []) parts.push('-p', p);
  for (const r of o.roles || []) parts.push('-r', r);
  if (o.no_role === 'direct') parts.push('-n', 'direct');
  else if (o.no_role) parts.push('-n');
  if (o.ask_access != null) parts.push('-a', String(o.ask_access));
  if (o.config_path) parts.push('-c', o.config_path);
  if (o.create_workspace) parts.push('-y');
  if (agentList(o.agent).length) parts.push('--agent', agentList(o.agent).join(','));
  const ide = [o.launch_ide === false ? 'none' : o.ide, o.attach && `attach=${o.attach}`].filter(Boolean);
  if (ide.length) parts.push('--ide', ide.join(','));
  if (o.git_clone != null) parts.push('--git', `clone=${o.git_clone}`);
  for (const f of o.policy_files || []) parts.push('--policy-file', f);
  if (o.region) parts.push('--region', o.region);
  parts.push(o.workspace || '<workspace>');
  return parts.join(' ');
}

/**
 * Edit session options wizard: shows the current options and allows editing each field.
 * Used for "Edit & Start again" on recent sessions.
 */
export async function editSessionOptions(
  api: ApiClient,
  initialOptions: StartSessionOptions
): Promise<StartSessionOptions | undefined> {
  const [config, hostProfiles, health] = await Promise.all([
    api.getConfig().catch(() => undefined),
    api.getAwsProfiles().catch(() => []),
    api.checkHealth().catch(() => undefined),
  ]);
  const serverPath = (p: string) => toServerPath(p, health?.platform);

  const options: StartSessionOptions = { ...initialOptions };

  // Edit workspace
  const workspaceItems: vscode.QuickPickItem[] = [
    { label: `$(check) Keep current: ${options.workspace}`, description: options.workspace },
    { label: '$(folder-opened) Choose a different folder…', description: 'file dialog' },
    { label: '$(edit) Type a path…', description: 'an absolute path' },
  ];
  const wsPick = await vscode.window.showQuickPick(workspaceItems, { title: 'Edit session: Workspace', placeHolder: 'Workspace directory' });
  if (!wsPick) {
    return undefined;
  }
  if (wsPick.label.includes('Choose a different folder')) {
    const picked = await vscode.window.showOpenDialog({ canSelectFolders: true, canSelectFiles: false, canSelectMany: false, openLabel: 'Use as workspace' });
    if (picked?.[0]) {
      options.workspace = serverPath(picked[0].fsPath);
    }
  } else if (wsPick.label.includes('Type a path')) {
    const newPath = await vscode.window.showInputBox({ title: 'Workspace path', prompt: 'Absolute path of the workspace directory', value: options.workspace });
    if (newPath) {
      options.workspace = newPath;
      options.create_workspace = true;
    }
  }

  // Edit profiles/permissions
  const permissionsDesc = (options.permissions || []).join(', ') || 'from config';
  const permPick = await vscode.window.showQuickPick([
    { label: `$(check) Keep current: ${permissionsDesc}`, value: 'keep' },
    { label: '$(edit) Change profiles and policies…', value: 'edit' },
  ], { title: 'Edit session: Profiles and policies' });
  if (!permPick) {
    return undefined;
  }
  if (permPick.value === 'edit') {
    const profiles = await pickProfiles(hostProfiles, config);
    if (profiles === undefined) {
      return undefined;
    }
    const permissions = await pickPermissions(profiles);
    if (permissions === undefined) {
      return undefined;
    }
    options.permissions = permissions;
  }

  // Edit role
  const rolesDesc = options.no_role === 'direct' ? "each profile's own credentials (-n direct)" : options.no_role ? "each profile's own role (-n)" : (options.roles || []).join(', ') || config?.role_name || 'CactusAgentRole';
  const rolePick = await vscode.window.showQuickPick([
    { label: `$(check) Keep current: ${rolesDesc}`, value: 'keep' },
    { label: '$(edit) Change role…', value: 'edit' },
  ], { title: 'Edit session: IAM role' });
  if (!rolePick) {
    return undefined;
  }
  if (rolePick.value === 'edit') {
    const role = await vscode.window.showInputBox({
      title: 'IAM role (-r)',
      prompt: ROLE_PROMPT(config?.role_name),
      placeHolder: config?.role_name || 'CactusAgentRole',
      value: options.no_role === 'direct' ? '-n direct' : options.no_role ? '-n' : (options.roles || [])[0] || '',
    });
    if (role === undefined) {
      return undefined;
    }
    setRole(options, role);
  }

  // Edit region
  const regionDesc = options.region || config?.region || 'from profile';
  const regionPick = await vscode.window.showQuickPick([
    { label: `$(check) Keep current: ${regionDesc}`, value: 'keep' },
    { label: '$(edit) Change region…', value: 'edit' },
  ], { title: 'Edit session: Region' });
  if (!regionPick) {
    return undefined;
  }
  if (regionPick.value === 'edit') {
    const region = await vscode.window.showInputBox({
      title: 'Region (--region)',
      prompt: "Empty keeps the config's or the profile's own region",
      placeHolder: config?.region || 'from profile',
      value: options.region || '',
    });
    if (region === undefined) {
      return undefined;
    }
    options.region = region.trim() || null;
  }

  // Edit ask_access
  const askDesc = options.ask_access != null ? String(options.ask_access) : `from config (${config ? String(config.ask_access) : 'true'})`;
  const askPick = await vscode.window.showQuickPick([
    { label: `$(check) Keep current: ${askDesc}`, value: null as boolean | null },
    { label: 'On', description: "the agent's managed instructions and cactus-perm", value: true as boolean | null },
    { label: 'Off', description: 'neither is mounted', value: false as boolean | null },
  ], { title: 'Edit session: Permission requests' });
  if (!askPick) {
    return undefined;
  }
  if (!askPick.label.includes('Keep current')) {
    options.ask_access = askPick.value;
  }

  // Edit the agents and the editor
  const agentsDesc = agentList(options.agent).join(', ') || `from config (${(config?.agents?.length ? config.agents : [config?.agent || 'claude-code']).join(', ')})`;
  const agentPick = await vscode.window.showQuickPick([
    { label: `$(check) Keep current: ${agentsDesc}, editor ${options.ide || `from config (${config?.ide || 'vscode'})`}${options.attach ? ` (${options.attach})` : ''}`, value: 'keep' },
    { label: '$(edit) Change the agents or the editor…', value: 'edit' },
  ], { title: 'Edit session: Agents and editor' });
  if (!agentPick) {
    return undefined;
  }
  if (agentPick.value === 'edit') {
    const choice = await pickAgentAndEditor(config, 'Edit session', 'Edit session', options);
    if (!choice) {
      return undefined;
    }
    options.agent = choice.agent;
    options.ide = choice.ide;
    options.attach = choice.attach;
  }

  // Edit launch_ide
  const idePick = await vscode.window.showQuickPick([
    { label: '$(play) Open the editor on the container', value: true },
    { label: '$(terminal) Do not open the editor (--ide none)', value: false },
  ], { title: 'Edit session: the editor window', placeHolder: options.launch_ide !== false ? 'Currently: open the editor' : 'Currently: no editor' });
  if (!idePick) {
    return undefined;
  }
  options.launch_ide = idePick.value;

  return options;
}
