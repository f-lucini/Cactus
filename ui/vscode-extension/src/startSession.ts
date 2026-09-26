/**
 * "Start New Session": a two-step wizard over the options of `cactus start`.
 *
 * 1. Host profiles (-p): a multi-select over ~/.aws; a glob typed in the
 *    filter box (dev-*) is offered as a pattern entry.
 * 2. Session policy (-p PROFILE=POLICY): the choices of the Web UI (from
 *    config, ReadOnlyAccess, PowerUserAccess, custom names/ARNs), for every
 *    selected profile or one by one.
 * Then "Start" (workspace: the open folder, everything else from the config)
 * or "Customize…" (workspace, --role, --region, --ask-access, --no-ide,
 * --policy-file, --config).
 */

import * as vscode from 'vscode';
import { ApiClient } from './api';
import { toServerPath } from './paths';
import type { ConfigInfo, StartSessionOptions } from './types';

type PolicyChoice = { label: string; description?: string; value: string | null | 'custom' | 'each' };

const POLICY_CHOICES: PolicyChoice[] = [
  { label: 'From config (default)', description: 'the policy the config maps to each profile', value: null },
  { label: 'ReadOnlyAccess', value: 'readonly' },
  { label: 'PowerUserAccess', value: 'poweruser' },
  { label: 'Custom…', description: 'managed policy names or ARNs (several: comma separated)', value: 'custom' },
];

interface ProfileItem extends vscode.QuickPickItem {
  pattern?: boolean;
  noAws?: boolean;
}

/** `--no-aws`: the sandbox without any credentials, offered first in the profile list. */
const NO_AWS_ITEM: ProfileItem = {
  label: '$(circle-slash) No AWS access',
  description: '--no-aws: no role assumed, ~/.aws not mounted; just the sandbox',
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
      { label: '$(settings-gear) Customize…', description: 'workspace, role, region, permission requests, agent, editor, policy file, config file', value: 'custom' },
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
    workspaceItems.push({ label: `$(history) ${ws.split(/[\\/]/).pop()}`, description: ws });
  }
  const wsPick = await vscode.window.showQuickPick(workspaceItems, { title: 'Customize (1/6): workspace', placeHolder: 'Workspace directory' });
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

  // Role
  const role = await vscode.window.showInputBox({
    title: 'Customize (2/6): IAM role (--role)',
    prompt: `Role name assumed in every account; empty keeps the config's (${config?.role_name || 'CactusAgentRole'}). Use PROFILE=ROLE for one profile.`,
    placeHolder: config?.role_name || 'CactusAgentRole',
  });
  if (role === undefined) {
    return undefined;
  }
  options.roles = role.trim() ? [role.trim()] : [];

  // Region
  const region = await vscode.window.showInputBox({
    title: 'Customize (3/6): region (--region)',
    prompt: "Empty keeps the config's or the profile's own region",
    placeHolder: config?.region || 'from profile',
  });
  if (region === undefined) {
    return undefined;
  }
  options.region = region.trim() || null;

  // Permission requests
  const askPick = await vscode.window.showQuickPick(
    [
      { label: `From config (${config ? String(config.ask_access) : 'true'})`, value: null },
      { label: 'On', description: "the agent's managed instructions and cactus-perm: it can ask for extra AWS access", value: true },
      { label: 'Off', description: 'neither is mounted', value: false },
    ],
    { title: 'Customize (4/6): permission requests (--ask-access)' }
  );
  if (!askPick) {
    return undefined;
  }
  options.ask_access = askPick.value;

  // Agent and editor
  const choice = await pickAgentAndEditor(config);
  if (!choice) {
    return undefined;
  }
  options.agent = choice.agent;
  options.ide = choice.ide;

  // IDE + files
  const idePick = await vscode.window.showQuickPick(
    [
      { label: '$(play) Open the editor on the container', value: 'ide' },
      { label: '$(terminal) Do not open the editor (--no-ide)', value: 'no-ide' },
      { label: '$(file) Also pick an inline policy file / config file…', value: 'files' },
    ],
    { title: 'Customize (6/6): the editor window' }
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
    const cfg = await vscode.window.showOpenDialog({ canSelectFiles: true, canSelectMany: false, openLabel: 'Use as config (--config)', title: 'Config file (--config), or cancel for the default', filters: { YAML: ['yaml', 'yml'] } });
    options.config_path = (cfg?.[0] && serverPath(cfg[0].fsPath)) || null;
    const ide = await vscode.window.showQuickPick(
      [{ label: 'Open the editor on the container', value: true }, { label: 'Do not open the editor (--no-ide)', value: false }],
      { title: 'The editor window' }
    );
    if (!ide) {
      return undefined;
    }
    options.launch_ide = ide.value;
  }

  return options;
}

const AGENTS = [
  { value: 'claude-code', label: 'Claude Code' },
  { value: 'codex', label: 'Codex' },
];
const EDITORS = [
  { value: 'vscode', label: 'VS Code', detail: 'Dev Containers' },
  { value: 'cursor', label: 'Cursor', detail: "Cursor's Dev Containers" },
  { value: 'kiro', label: 'Kiro', detail: 'over SSH: needs Open Remote - SSH, and the Dev Containers CLI' },
];

/** --agent and --ide; null keeps the config's. undefined when cancelled. */
async function pickAgentAndEditor(config?: ConfigInfo): Promise<{ agent: string | null; ide: string | null } | undefined> {
  const name = (list: { value: string; label: string }[], value?: string) => list.find((i) => i.value === value)?.label || value;
  const agent = await vscode.window.showQuickPick(
    [{ label: `From config (${name(AGENTS, config?.agent) || 'Claude Code'})`, value: null as string | null },
     ...AGENTS.map((a) => ({ label: a.label, value: a.value as string | null }))],
    { title: 'Customize (5/6): coding agent (--agent)' }
  );
  if (!agent) {
    return undefined;
  }
  const ide = await vscode.window.showQuickPick(
    [{ label: `From config (${name(EDITORS, config?.ide) || 'VS Code'})`, value: null as string | null },
     ...EDITORS.map((e) => ({ label: e.label, description: e.detail, value: e.value as string | null }))],
    { title: 'Customize (5/6): editor (--ide)' }
  );
  if (!ide) {
    return undefined;
  }
  return { agent: agent.value, ide: ide.value };
}

/** The equivalent terminal command, shown while starting. */
export function describeOptions(o: StartSessionOptions): string {
  const parts = ['cactus start'];
  if (o.config_path) parts.push('-c', o.config_path);
  if (o.no_aws) parts.push('--no-aws');
  else for (const p of o.permissions || []) parts.push('-p', p);
  for (const f of o.policy_files || []) parts.push('--policy-file', f);
  for (const r of o.roles || []) parts.push('--role', r);
  if (o.region) parts.push('--region', o.region);
  if (o.ask_access != null) parts.push('--ask-access', String(o.ask_access));
  if (o.agent) parts.push('--agent', o.agent);
  if (o.ide) parts.push('--ide', o.ide);
  if (o.create_workspace) parts.push('--yes');
  if (o.launch_ide === false) parts.push('--no-ide');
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
  const rolesDesc = (options.roles || []).join(', ') || config?.role_name || 'CactusAgentRole';
  const rolePick = await vscode.window.showQuickPick([
    { label: `$(check) Keep current: ${rolesDesc}`, value: 'keep' },
    { label: '$(edit) Change role…', value: 'edit' },
  ], { title: 'Edit session: IAM role' });
  if (!rolePick) {
    return undefined;
  }
  if (rolePick.value === 'edit') {
    const role = await vscode.window.showInputBox({
      title: 'IAM role (--role)',
      prompt: `Role name assumed in every account; empty keeps the config's (${config?.role_name || 'CactusAgentRole'}). Use PROFILE=ROLE for one profile.`,
      placeHolder: config?.role_name || 'CactusAgentRole',
      value: (options.roles || [])[0] || '',
    });
    if (role === undefined) {
      return undefined;
    }
    options.roles = role.trim() ? [role.trim()] : [];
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
    { label: 'On', description: 'managed CLAUDE.md and cactus-perm', value: true as boolean | null },
    { label: 'Off', description: 'neither is mounted', value: false as boolean | null },
  ], { title: 'Edit session: Permission requests' });
  if (!askPick) {
    return undefined;
  }
  if (!askPick.label.includes('Keep current')) {
    options.ask_access = askPick.value;
  }

  // Edit launch_ide
  const idePick = await vscode.window.showQuickPick([
    { label: '$(play) Open the editor on the container', value: true },
    { label: '$(terminal) Do not open the editor (--no-ide)', value: false },
  ], { title: 'Edit session: the editor window', placeHolder: options.launch_ide !== false ? 'Currently: open the editor' : 'Currently: no editor' });
  if (!idePick) {
    return undefined;
  }
  options.launch_ide = idePick.value;

  return options;
}
