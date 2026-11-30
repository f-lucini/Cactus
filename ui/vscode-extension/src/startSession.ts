/**
 * "Start New Session": a two-step wizard over the options of `cactus start`.
 *
 * 1. Host profiles (-p): a multi-select over ~/.aws; a glob typed in the
 *    filter box (dev-*) is offered as a pattern entry.
 * 2. Session policy (-p PROFILE=POLICY): the choices of the Web UI (from
 *    config, readonly, PowerUserAccess, custom names/ARNs), for every
 *    selected profile or one by one.
 * Then "Start" (workspace: the open folder, everything else from the config)
 * or "Customize…" (workspace, --git clone=, --region, -a, --agent (one or
 * both), --ide (the editor, how it attaches, or none), --policy-file, -c).
 */

import * as vscode from 'vscode';
import { ApiClient } from './api';
import { toServerPath, workspaceName } from './paths';
import type { ConfigInfo, StartSessionOptions } from './types';

type PolicyChoice = { label: string; description?: string; value: string | null | 'custom' | 'each' };

const POLICY_CHOICES: PolicyChoice[] = [
  { label: "Each profile's policy (config default)", description: 'what the config maps to each profile', value: null },
  { label: 'readonly', description: "Cactus's compact read-only policy", value: 'readonly' },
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
  description: '-p none: no AWS credentials; ~/.aws holds at most the agent\'s own Bedrock profile',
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
      placeHolder: 'readonly, arn:aws:iam::123456789012:policy/Mine',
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
    region: null,
    ask_access: null,
    launch_ide: true,
    create_workspace: false,
    config_path: null,
  };

  const finalPick = await vscode.window.showQuickPick(
    [
      { label: '$(play) Start', description: currentFolder ? `workspace: ${currentFolder}` : 'choose the workspace folder', value: 'start' },
      { label: '$(settings-gear) Customize…', description: 'workspace, clone mode, region, permission requests, agent, editor, policy file, config file', value: 'custom' },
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
  const wsPick = await vscode.window.showQuickPick(workspaceItems, { title: 'Customize (1/7): workspace', placeHolder: 'Workspace directory' });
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
  const clonePick = await pickClone(config, 'Customize (2/7): where the agent works (--git clone=)');
  if (!clonePick) {
    return undefined;
  }
  options.git_clone = clonePick.value;

  // Region
  const region = await vscode.window.showInputBox({
    title: 'Customize (3/7): region (--region)',
    prompt: "Empty keeps the config's or the profile's own region",
    placeHolder: config?.region || 'from profile',
  });
  if (region === undefined) {
    return undefined;
  }
  options.region = region.trim() || null;

  // Permission requests
  const askPick = await pickAsk(config, 'Customize (4/7): permission requests (-a)');
  if (!askPick) {
    return undefined;
  }
  options.ask_access = askPick.value;

  // Agents and editor
  const choice = await pickAgentAndEditor(config, 'Customize (5/7)', 'Customize (6/7)');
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
    { title: 'Customize (7/7): the editor window' }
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

/** The equivalent terminal command, shown while starting: the options this wizard sets, in the order cactus start -h lists them. */
export function describeOptions(o: StartSessionOptions): string {
  const parts = ['cactus start'];
  if (o.no_aws) parts.push('-p', 'none');
  else for (const p of o.permissions || []) parts.push('-p', p);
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

type EditStep = 'start' | 'workspace' | 'aws' | 'region' | 'clone' | 'ask' | 'agents' | 'window' | 'policyFile' | 'configFile';
interface EditItem extends vscode.QuickPickItem {
  step: EditStep;
}

/**
 * "Edit & Start again": every main option at once, each with its value; picking one changes it and comes back
 * here, so nothing is hidden behind steps and a change is never lost to an Esc further on. Start runs it.
 * Options this list does not show (a task, the Web UI's own) are kept as the session recorded them.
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
  const fromConfig = (what: string) => `${what} (config default)`;
  const onOff = (value: boolean | null | undefined, configured: boolean) =>
    value == null ? fromConfig(configured ? 'on' : 'off') : value ? 'on' : 'off';
  const configAgents = config?.agents?.length ? config.agents : [config?.agent || 'claude-code'];
  const describe = (step: EditStep): string => {
    switch (step) {
      case 'workspace': return `${options.workspace || '<choose one>'}${options.create_workspace ? ' (made if missing)' : ''}`;
      case 'aws': return options.no_aws ? 'none (-p none)' : (options.permissions || []).join(', ') || fromConfig((config?.profiles || []).join(', ') || 'default');
      case 'region': return options.region || fromConfig(config?.region || "the profile's");
      case 'clone': return options.git_clone == null ? fromConfig(config?.git?.clone ? 'on a copy' : 'in the workspace')
        : options.git_clone ? 'on a copy (clone mode)' : 'in the workspace';
      case 'ask': return onOff(options.ask_access, config?.ask_access ?? true);
      case 'agents': return `${agentList(options.agent).join(', ') || fromConfig(configAgents.join(', '))} · editor ${options.ide || fromConfig(config?.ide || 'vscode')}${options.attach ? ` (${options.attach})` : ''}`;
      case 'window': return options.launch_ide === false ? 'not opened (--ide none)' : 'opened on the container';
      case 'policyFile': return (options.policy_files || []).join(', ') || 'none';
      case 'configFile': return options.config_path || fromConfig('~/.cactus/cactus.yaml');
      default: return '';
    }
  };
  const rows: [EditStep, string][] = [
    ['workspace', '$(folder) Workspace'],
    ['aws', '$(cloud) AWS profiles and policies'],
    ['region', '$(globe) Region'],
    ['clone', '$(repo-clone) Where the agent works'],
    ['ask', '$(shield) Permission requests'],
    ['agents', '$(hubot) Agents and editor'],
    ['window', '$(window) Editor window'],
    ['policyFile', '$(file-code) Inline policy file'],
    ['configFile', '$(gear) Config file (-c)'],
  ];

  for (;;) {
    const items: EditItem[] = [
      { step: 'start', label: '$(play) Start with these options', detail: describeOptions(options) },
      { step: 'start', label: '', kind: vscode.QuickPickItemKind.Separator },
      ...rows.map(([step, label]) => ({ step, label, description: describe(step) })),
    ];
    const pick = await vscode.window.showQuickPick(items, {
      title: 'Edit & Start again', placeHolder: 'Pick an option to change it; Start when ready', matchOnDescription: true,
    });
    if (!pick) {
      return undefined;
    }
    if (pick.step === 'start' && options.workspace) {
      return options;
    }
    await editStep(pick.step === 'start' ? 'workspace' : pick.step, options, { config, hostProfiles, serverPath });
  }
}

/** One option of "Edit & Start again" changed; cancelling a step leaves the option as it was. */
async function editStep(step: EditStep, options: StartSessionOptions, ctx: {
  config: ConfigInfo | undefined;
  hostProfiles: Array<{ name: string; region?: string | null }>;
  serverPath: (p: string) => string;
}): Promise<void> {
  const { config, serverPath } = ctx;
  switch (step) {
    case 'workspace': {
      const pick = await vscode.window.showQuickPick([
        { label: '$(folder-opened) Choose a folder…', description: 'file dialog', value: 'dialog' },
        { label: '$(edit) Type a path…', description: 'an absolute path; a missing directory is created', value: 'type' },
      ], { title: 'Workspace', placeHolder: `Now: ${options.workspace || 'none'}` });
      if (pick?.value === 'dialog') {
        const picked = await vscode.window.showOpenDialog({ canSelectFolders: true, canSelectFiles: false, canSelectMany: false, openLabel: 'Use as workspace' });
        if (picked?.[0]) {
          options.workspace = serverPath(picked[0].fsPath);
          options.create_workspace = false;
        }
      } else if (pick?.value === 'type') {
        const typed = await vscode.window.showInputBox({ title: 'Workspace path', prompt: 'Absolute path of the workspace directory', value: options.workspace });
        if (typed?.trim()) {
          options.workspace = typed.trim();
          options.create_workspace = true;
        }
      }
      return;
    }
    case 'aws': {
      const profiles = await pickProfiles(ctx.hostProfiles, config);
      if (profiles === undefined) {
        return;
      }
      if (profiles.length === 1 && profiles[0] === NO_AWS) {
        options.no_aws = true;
        options.permissions = [];
        return;
      }
      const permissions = await pickPermissions(profiles);
      if (permissions !== undefined) {
        options.no_aws = false;
        options.permissions = permissions;
      }
      return;
    }
    case 'region': {
      const region = await vscode.window.showInputBox({
        title: 'Region (--region)', prompt: "Empty keeps the config's or the profile's own region",
        placeHolder: config?.region || 'from profile', value: options.region || '',
      });
      if (region !== undefined) {
        options.region = region.trim() || null;
      }
      return;
    }
    case 'clone': {
      const pick = await pickClone(config, 'Where the agent works (--git clone=)');
      if (pick) {
        options.git_clone = pick.value;
      }
      return;
    }
    case 'ask': {
      const pick = await pickAsk(config, 'Permission requests (-a)');
      if (pick) {
        options.ask_access = pick.value;
      }
      return;
    }
    case 'agents': {
      const choice = await pickAgentAndEditor(config, 'Agents', 'Editor', options);
      if (choice) {
        options.agent = choice.agent;
        options.ide = choice.ide;
        options.attach = choice.attach;
      }
      return;
    }
    case 'window': {
      const pick = await vscode.window.showQuickPick([
        { label: '$(play) Open the editor on the container', value: true },
        { label: '$(terminal) Do not open the editor (--ide none)', value: false },
      ], { title: 'The editor window' });
      if (pick) {
        options.launch_ide = pick.value;
      }
      return;
    }
    case 'policyFile': {
      const pick = await vscode.window.showQuickPick([
        { label: '$(file) Choose a JSON file…', value: 'choose' },
        { label: '$(close) None', value: 'none' },
      ], { title: 'Inline policy file (--policy-file)', placeHolder: `Now: ${(options.policy_files || []).join(', ') || 'none'}` });
      if (pick?.value === 'none') {
        options.policy_files = [];
      } else if (pick?.value === 'choose') {
        const inline = await vscode.window.showOpenDialog({ canSelectFiles: true, canSelectMany: false, openLabel: 'Use as inline policy', filters: { JSON: ['json'] } });
        if (!inline?.[0]) {
          return;
        }
        const profiles = (options.permissions || []).map((p) => p.split('=')[0]).filter((p, i, all) => p && all.indexOf(p) === i);
        const scope = profiles.length
          ? await vscode.window.showQuickPick([{ label: 'Every profile' }, ...profiles.map((p) => ({ label: p }))], { title: 'Apply the inline policy to' })
          : { label: 'Every profile' };
        if (scope) {
          const path = serverPath(inline[0].fsPath);
          options.policy_files = [scope.label === 'Every profile' ? path : `${scope.label}=${path}`];
        }
      }
      return;
    }
    case 'configFile': {
      const pick = await vscode.window.showQuickPick([
        { label: '$(file) Choose a YAML file…', value: 'choose' },
        { label: fromDefault('The default'), value: 'default' },
      ], { title: 'Config file (-c)', placeHolder: `Now: ${options.config_path || 'the default'}` });
      if (pick?.value === 'default') {
        options.config_path = null;
      } else if (pick?.value === 'choose') {
        const cfg = await vscode.window.showOpenDialog({ canSelectFiles: true, canSelectMany: false, openLabel: 'Use as config (-c)', filters: { YAML: ['yaml', 'yml'] } });
        if (cfg?.[0]) {
          options.config_path = serverPath(cfg[0].fsPath);
        }
      }
      return;
    }
    default:
      return;
  }
}

function fromDefault(label: string): string {
  return `${label} (~/.cactus/cactus.yaml)`;
}

/** --git clone=: the config's choice once, as "(config default)", which keeps the config's (null). */
function pickClone(config: ConfigInfo | undefined, title: string) {
  return vscode.window.showQuickPick(
    [
      { label: 'In the workspace', description: 'the container edits the folder itself', value: false as boolean | null },
      { label: 'On a copy (clone mode)', description: 'a copy of the repository; its branches come back only when you approve them', value: true as boolean | null },
    ].map((o) => (o.value === (config?.git?.clone ?? false) ? { ...o, label: `${o.label} (config default)`, value: null } : o)),
    { title }
  );
}

/** -a: the config's choice once, as "(config default)", which keeps the config's (null). */
function pickAsk(config: ConfigInfo | undefined, title: string) {
  return vscode.window.showQuickPick(
    [
      { label: 'On', description: "the agent's managed instructions and cactus-perm: it can ask for extra AWS access", value: true as boolean | null },
      { label: 'Off', description: 'neither is mounted', value: false as boolean | null },
    ].map((o) => (o.value === (config?.ask_access ?? true) ? { ...o, label: `${o.label} (config default)`, value: null } : o)),
    { title }
  );
}
