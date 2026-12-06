/**
 * VS Code extension entry point for cactus.
 *
 * Sessions (start with the CLI's options, stop, details), permission
 * requests (approve / always / edit / deny, with native notifications) and
 * reports (scan with a level, view) live in the sidebar; every other page
 * is the Web UI's, one click away (Open Web UI Page…, by the groups of its
 * sidebar), and the config file opens in the editor.
 */

import * as vscode from 'vscode';
import { API_REVISION, ApiClient } from './api';
import { mintLoginCode, withLoginCode } from './auth';
import { serverCommandLine, serverTerminalOptions, toClientPath, workspaceName } from './paths';
import { WebSocketClient } from './websocket';
import { SessionTreeProvider, SessionTreeItem, describeAgents, describePermissions } from './sessionTreeProvider';
import { PermissionTreeProvider, PermissionTreeItem } from './permissionTreeProvider';
import { ReportTreeProvider, ReportTreeItem } from './reportTreeProvider';
import { answerRequest, showRequestDetails, type AnswerPreset, type PermissionRef } from './permissions';
import { describeOptions, editSessionOptions, startSessionWizard } from './startSession';
import type {
  NotificationList,
  PermissionRequestInfo,
  ReportLevel,
  StartSessionOptions,
  WSEvent,
} from './types';

let outputChannel: vscode.OutputChannel;

// What updates the extension from the Cactus checkout (docs/ui.md, Updating).
const REINSTALL = 'cd ui/vscode-extension && npm install && npm run package && code --install-extension cactus-*.vsix --force';

/**
 * The extension and the server come from the same checkout, and an update
 * rebuilds neither: a server newer than this build has options it does not
 * show, an older one lacks what it asks for.
 */
async function warnOnRevision(revision: number, wslDistro: string | undefined): Promise<void> {
  if (revision > API_REVISION) {
    const choice = await vscode.window.showWarningMessage(
      'This Cactus extension is older than the Cactus server: options added since are missing from it. '
      + 'Reinstall it from the Cactus checkout, then run "Developer: Reload Window".', 'Copy command');
    if (choice === 'Copy command') {
      await vscode.env.clipboard.writeText(REINSTALL);
    }
  } else if (revision < API_REVISION) {
    const choice = await vscode.window.showWarningMessage(
      'The Cactus API server is older than this extension (it was started before the last update): restart it.',
      'Copy command');
    if (choice === 'Copy command') {
      await vscode.env.clipboard.writeText(serverCommandLine('cactus-ui --stop && cactus-ui --no-browser', wslDistro));
    }
  }
}

/** The Web UI's pages, by the groups of its sidebar: [label, hash, what it holds]. */
const WEB_UI_PAGES: { group: string; pages: [string, string, string][] }[] = [
  { group: 'Sessions', pages: [
    ['Local', '#/sessions', 'Sessions on this computer'],
    ['Remote', '#/remote', 'Sessions on an EC2 instance'],
  ] },
  { group: 'Governance', pages: [
    ['Permissions', '#/permissions', 'Requests, grants, session policies'],
    ['Guardrails', '#/guardrails', 'Network, git, the agent\'s tools, canaries'],
  ] },
  { group: 'Observability', pages: [
    ['Analysis', '#/reports', 'What each session did in AWS; alerts and budgets'],
    ['Mobile', '#/mobile', 'Telegram, phone sign-in'],
  ] },
  { group: 'Other', pages: [
    ['Settings', '#/settings', 'Configuration files, AWS access'],
    ['Documentation', '#/docs', ''],
  ] },
];

export async function activate(context: vscode.ExtensionContext) {
  outputChannel = vscode.window.createOutputChannel('Cactus');
  context.subscriptions.push(outputChannel);

  const api = new ApiClient();
  // Said once per revision seen: the token is read again at every (re)connect.
  let revisionSeen: number | undefined;
  api.onRevision = (revision) => {
    if (revision === revisionSeen) return;
    revisionSeen = revision;
    void warnOnRevision(revision, api.wslDistro);
  };
  // Read the token file on every (re)connect: a new token then needs no reload.
  const ws = new WebSocketClient((baseUrl) => api.getToken(true, baseUrl), () => api.baseUrl);

  // Tree providers
  const sessionProvider = new SessionTreeProvider(api);
  const permissionProvider = new PermissionTreeProvider(api);
  const reportProvider = new ReportTreeProvider(api);

  context.subscriptions.push(
    vscode.window.registerTreeDataProvider('cactus.sessions', sessionProvider),
    vscode.window.registerTreeDataProvider('cactus.permissions', permissionProvider),
    vscode.window.registerTreeDataProvider('cactus.reports', reportProvider)
  );

  const refreshAll = async () => {
    try {
      const sessions = await api.getSessions();
      sessionProvider.refresh();
      await permissionProvider.loadPermissions(sessions);
      reportProvider.refresh();
    } catch (error) {
      outputChannel.appendLine(`Refresh error: ${error}`);
    }
  };

  const register = (command: string, handler: (...args: unknown[]) => unknown) =>
    context.subscriptions.push(vscode.commands.registerCommand(command, handler));

  // Open the Web UI with a `?theme=` hint so its "auto" theme matches VS Code's,
  // signed in with a one-time login code (auth.ts): nothing to type in the browser.
  const openWebUI = async (hash = '') => {
    const kind = vscode.window.activeColorTheme.kind;
    const light = kind === vscode.ColorThemeKind.Light || kind === vscode.ColorThemeKind.HighContrastLight;
    // The Web UI's port changes at every server start: the API says where it is this time.
    const token = await api.getToken(true);
    const ui = token ? await api.uiUrl() : undefined;
    if (!token || !ui) {
      vscode.window.showErrorMessage(`No Cactus server proved itself at ${api.baseUrl}: start it with "Cactus: Start API Server".`);
      return false;
    }
    return vscode.env.openExternal(vscode.Uri.parse(`${ui}/?theme=${light ? 'light' : 'dark'}${withLoginCode(hash, mintLoginCode(token, api.serverNow()))}`, true));
  };

  // The request a command acts on: the tree item it was invoked on, else the user picks one.
  // Nothing else: a command can be invoked by any extension with any argument, and an
  // object shaped like a request must not become an approval nobody chose.
  const resolvePermission = async (item?: unknown): Promise<PermissionRef | undefined> => {
    if (item instanceof PermissionTreeItem && item.sessionId && item.request) {
      return { sessionId: item.sessionId, request: item.request };
    }
    const pending = permissionProvider.all();
    if (pending.length === 0) {
      vscode.window.showInformationMessage('No pending permission requests');
      return undefined;
    }
    if (pending.length === 1) {
      return pending[0];
    }
    const pick = await vscode.window.showQuickPick(
      pending.map((p) => ({ label: `#${p.request.id} ${p.request.profile}`, description: p.request.reason.slice(0, 80), value: p })),
      { placeHolder: 'Which request?' }
    );
    return pick?.value;
  };

  const respond = async (item: unknown, preset?: AnswerPreset) => {
    const ref = await resolvePermission(item);
    if (ref) {
      await answer(ref, preset);
    }
  };

  // A notification's "Answer…": always through the answer dialog, never a preset.
  const answer = async (ref: PermissionRef, preset?: AnswerPreset) => {
    try {
      const action = await answerRequest(api, ref, preset);
      if (action) {
        vscode.window.showInformationMessage(`Permission request #${ref.request.id}: ${action === 'deny' ? 'denied' : action === 'always' ? 'approved for this workspace' : 'approved for this session'}`);
        permissionProvider.removePermission(ref.sessionId, ref.request.id);
      }
    } catch (error) {
      vscode.window.showErrorMessage(`Failed to answer: ${error instanceof Error ? error.message : 'Unknown error'}`);
    }
  };

  // Handle WebSocket events
  context.subscriptions.push(
    ws.onEvent((event) => {
      if (['permissions_removed', 'credentials_revoked', 'permission_responded', 'permission_analysis'].includes(event.type)) {
        void refreshAll();  // the grants listed under the requests changed
      }
      return handleWebSocketEvent(event, sessionProvider, permissionProvider, reportProvider, (ref) => answer(ref));
    })
  );
  ws.connect();
  context.subscriptions.push(new vscode.Disposable(() => ws.disconnect()));

  // Another server address: the socket moves there at once rather than at its
  // next drop, and the views reload. The token goes there only once that
  // server has proved it holds it (ApiClient.getToken).
  context.subscriptions.push(vscode.workspace.onDidChangeConfiguration((e) => {
    if (e.affectsConfiguration('cactus.apiUrl')) {
      ws.reconnect();
      void refreshAll();
    }
  }));

  register('cactus.refresh', refreshAll);

  // --- granted permissions (Permissions view, below the pending requests) ---

  const showWarnings = (warnings: string[]) => {
    for (const w of warnings) {
      vscode.window.showWarningMessage(w);
    }
  };

  register('cactus.removeGrant', async (item?: unknown) => {
    if (!(item instanceof PermissionTreeItem) || !item.sessionId || !item.grant) {
      return;
    }
    const grant = item.grant;
    const saved = grant.scope === 'workspace' ? ' It is also removed from the workspace, so later sessions do not get it.' : '';
    const confirm = await vscode.window.showWarningMessage(
      `Take back ${grant.id.startsWith('saved-') ? 'the saved grants' : `permission #${grant.id}`} (${grant.profile})?`,
      { modal: true, detail: `New credentials without it replace the old ones. Copies issued before stay valid until they expire (30 minutes at most), except on a cactus role, where they are revoked.${saved}` },
      'Take back'
    );
    if (confirm !== 'Take back') {
      return;
    }
    try {
      showWarnings((await api.removeGrant(item.sessionId, grant.id)).warnings);
      vscode.window.showInformationMessage(`Permission taken back from ${grant.profile}.`);
    } catch (error) {
      vscode.window.showErrorMessage(`Failed to take the permission back: ${error instanceof Error ? error.message : 'Unknown error'}`);
    }
    await refreshAll();
  });

  register('cactus.revokeAwsSession', async (item?: unknown) => {
    if (!(item instanceof PermissionTreeItem) || !item.session) {
      return;
    }
    const confirm = await vscode.window.showWarningMessage(
      `Revoke the AWS credentials of session ${item.session.session_id}?`,
      { modal: true, detail: 'The container keeps running without AWS access: renewal stops, the credential files are deleted and further requests are refused. Copies issued so far stay valid until they expire (30 minutes at most), except on a cactus role, where they are revoked. Start a new session to get AWS access back.' },
      'Revoke'
    );
    if (confirm !== 'Revoke') {
      return;
    }
    try {
      showWarnings((await api.revokeCredentials(item.session.session_id)).warnings);
      vscode.window.showInformationMessage('AWS credentials revoked; the container keeps running.');
    } catch (error) {
      vscode.window.showErrorMessage(`Failed to revoke: ${error instanceof Error ? error.message : 'Unknown error'}`);
    }
    await refreshAll();
  });

  // --- sessions ---

  register('cactus.startSession', async () => {
    if (!(await api.isServerRunning())) {
      const choice = await vscode.window.showWarningMessage('The Cactus API server is not running.', 'Start server');
      if (choice === 'Start server') {
        await vscode.commands.executeCommand('cactus.startServer');
      }
      return;
    }
    const options = await startSessionWizard(api);
    if (!options) {
      return;
    }
    try {
      const result = await api.startSession(options);
      vscode.window.showInformationMessage(`Session ${result.session_id} starting: ${describeOptions(options)}`);
      await refreshAll();
    } catch (error) {
      vscode.window.showErrorMessage(`Failed to start session: ${error instanceof Error ? error.message : 'Unknown error'}`);
    }
  });

  register('cactus.stopSession', async (item?: unknown) => {
    let sessionId = typeof item === 'string' ? item : item instanceof SessionTreeItem ? item.session?.session_id : undefined;
    if (!sessionId) {
      const running = (await api.getSessions().catch(() => [])).filter((s) => s.status === 'running' || s.status === 'starting');
      const pick = await vscode.window.showQuickPick(
        running.map((s) => ({ label: workspaceName(s.workspace) || s.session_id, description: s.session_id })),
        { placeHolder: 'Session to stop' }
      );
      sessionId = pick?.description;
    }
    if (!sessionId) {
      return;
    }
    const confirm = await vscode.window.showWarningMessage(`Stop session ${sessionId}?`, { modal: true }, 'Stop');
    if (confirm !== 'Stop') {
      return;
    }
    try {
      await api.stopSession(sessionId);
      vscode.window.showInformationMessage(`Session ${sessionId} stopping...`);
      await refreshAll();
    } catch (error) {
      vscode.window.showErrorMessage(`Failed to stop session: ${error instanceof Error ? error.message : 'Unknown error'}`);
    }
  });

  register('cactus.restartSession', async (item?: unknown) => {
    let sessionId = typeof item === 'string' ? item : item instanceof SessionTreeItem ? item.session?.session_id : undefined;
    if (!sessionId) {
      const stopped = (await api.getSessions().catch(() => [])).filter((s) => s.status === 'stopped');
      const pick = await vscode.window.showQuickPick(
        stopped.map((s) => ({ label: workspaceName(s.workspace) || s.session_id, description: s.session_id })),
        { placeHolder: 'Session to restart' }
      );
      sessionId = pick?.description;
    }
    if (!sessionId) {
      return;
    }
    try {
      const result = await api.restartSession(sessionId);
      vscode.window.showInformationMessage(`Session ${result.session_id} starting (restarted from ${sessionId})`);
      await refreshAll();
    } catch (error) {
      vscode.window.showErrorMessage(`Failed to restart session: ${error instanceof Error ? error.message : 'Unknown error'}`);
    }
  });

  register('cactus.editAndRestartSession', async (item?: unknown) => {
    let sessionId = typeof item === 'string' ? item : item instanceof SessionTreeItem ? item.session?.session_id : undefined;
    if (!sessionId) {
      const stopped = (await api.getSessions().catch(() => [])).filter((s) => s.status === 'stopped');
      const pick = await vscode.window.showQuickPick(
        stopped.map((s) => ({ label: workspaceName(s.workspace) || s.session_id, description: s.session_id })),
        { placeHolder: 'Session to edit and restart' }
      );
      sessionId = pick?.description;
    }
    if (!sessionId) {
      return;
    }
    try {
      const detail = await api.getSession(sessionId);
      if (!detail.start_options) {
        vscode.window.showErrorMessage('This session has no recorded start options. Use "Start New Session" instead.');
        return;
      }
      const options = await editSessionOptions(api, detail.start_options as StartSessionOptions);
      if (!options) {
        return;
      }
      const result = await api.startSession(options);
      vscode.window.showInformationMessage(`Session ${result.session_id} starting: ${describeOptions(options)}`);
      await refreshAll();
    } catch (error) {
      vscode.window.showErrorMessage(`Failed to start session: ${error instanceof Error ? error.message : 'Unknown error'}`);
    }
  });

  register('cactus.viewSession', async (sessionId: unknown) => {
    if (typeof sessionId !== 'string') {
      return;
    }
    try {
      const detail = await api.getSession(sessionId);
      const items: vscode.QuickPickItem[] = [
        { label: 'Session ID', description: detail.session_id },
        { label: 'Status', description: detail.status + (detail.error ? ` — ${detail.error}` : '') },
        { label: 'Workspace', description: detail.workspace || 'Unknown' },
        { label: 'Permissions', description: describePermissions(detail.permissions) },
      ];
      if (describeAgents(detail.agents, detail.ide)) {
        items.push({ label: 'Agent', description: describeAgents(detail.agents, detail.ide) });
      }
      if (detail.start_time) {
        items.push({ label: 'Started', description: new Date(detail.start_time).toLocaleString() });
      }
      if (detail.end_time) {
        items.push({ label: 'Ended', description: new Date(detail.end_time).toLocaleString() });
      }
      for (const p of detail.profiles) {
        const cred = detail.credentials[p.name];
        const remaining = cred?.expires_in_seconds != null ? ` (${Math.floor(cred.expires_in_seconds / 60)}m remaining)` : '';
        const source = p.role_arn ? ` · role ${p.role_arn}` : p.caller_arn ? ` · scoped from ${p.caller_arn}` : '';
        items.push({ label: `Profile ${p.name}`, description: `${p.account_id || ''}${source}`, detail: cred ? `credentials ${cred.status}${remaining}` : undefined });
      }
      if (detail.pending_permissions.length > 0) {
        items.push({ label: '$(shield) Pending permission requests', description: `${detail.pending_permissions.length} — answer them from the Permission Requests view` });
      }
      for (const f of detail.git_findings) {
        items.push({ label: '$(git-commit) Git finding', description: f });
      }
      const actions: vscode.QuickPickItem[] = [];
      if (detail.status === 'running' || detail.status === 'starting') {
        actions.push({ label: '$(debug-stop) Stop this session' });
      }
      if (detail.status === 'stopped' && detail.start_options) {
        actions.push({ label: '$(play) Start again', description: 'same options' });
        actions.push({ label: '$(settings-gear) Edit & Start again', description: 'modify options before starting' });
      }
      actions.push({ label: '$(browser) Open in the Web UI' });
      const pick = await vscode.window.showQuickPick([...items, { label: '', kind: vscode.QuickPickItemKind.Separator }, ...actions], { title: `Session ${sessionId}` });
      if (pick?.label.includes('Stop this session')) {
        await vscode.commands.executeCommand('cactus.stopSession', sessionId);
      } else if (pick?.label.includes('Start again') && !pick?.label.includes('Edit')) {
        await vscode.commands.executeCommand('cactus.restartSession', sessionId);
      } else if (pick?.label.includes('Edit & Start again')) {
        await vscode.commands.executeCommand('cactus.editAndRestartSession', sessionId);
      } else if (pick?.label.includes('Open in the Web UI')) {
        await openWebUI('#/sessions');
      }
    } catch (error) {
      vscode.window.showErrorMessage(`Failed to load session: ${error instanceof Error ? error.message : 'Unknown error'}`);
    }
  });

  // --- permissions ---

  register('cactus.answerPermission', (item?: unknown) => respond(item));
  register('cactus.approvePermission', (item?: unknown) => respond(item, 'approve'));
  register('cactus.alwaysPermission', (item?: unknown) => respond(item, 'always'));
  register('cactus.editPermission', (item?: unknown) => respond(item, 'edit'));
  register('cactus.denyPermission', (item?: unknown) => respond(item, 'deny'));
  register('cactus.viewPermission', async (item?: unknown) => {
    const ref = await resolvePermission(item);
    if (ref) {
      await showRequestDetails(ref);
    }
  });

  // --- reports ---

  register('cactus.viewReport', async (item?: unknown) => {
    const sessionId = typeof item === 'string' ? item : item instanceof ReportTreeItem ? item.report?.session_id : undefined;
    if (!sessionId) {
      vscode.window.showErrorMessage('No session selected');
      return;
    }
    try {
      const report = await api.getReportContent(sessionId);
      const doc = await vscode.workspace.openTextDocument({ content: report.markdown, language: 'markdown' });
      await vscode.window.showTextDocument(doc, { preview: true });
      await vscode.commands.executeCommand('markdown.showPreviewToSide', doc.uri).then(undefined, () => undefined);
    } catch (error) {
      vscode.window.showErrorMessage(`Failed to load report: ${error instanceof Error ? error.message : 'Unknown error'}`);
    }
  });

  register('cactus.generateReport', async (item?: unknown) => {
    const sessionId = typeof item === 'string' ? item : item instanceof ReportTreeItem ? item.report?.session_id : undefined;
    if (!sessionId) {
      vscode.window.showErrorMessage('No session selected');
      return;
    }
    const level = await vscode.window.showQuickPick(
      [
        { label: 'critical', description: 'write events (default)', value: 'critical' as ReportLevel },
        { label: 'medium', value: 'medium' as ReportLevel },
        { label: 'low', description: 'read events too', value: 'low' as ReportLevel },
      ],
      { title: `Scan ${sessionId}: report level (cactus scan --level)` }
    );
    if (!level) {
      return;
    }
    const analysis = await vscode.window.showQuickPick(
      [
        { label: 'Evidence + AI analysis', description: 'Claude or Codex in the sandbox, or Amazon Nova (analysis.engine)', value: false },
        { label: 'Evidence only (--no-analysis)', value: true },
      ],
      { title: 'Analysis' }
    );
    if (!analysis) {
      return;
    }
    try {
      await api.generateReport(sessionId, { level: level.value, noAnalysis: analysis.value });
      vscode.window.showInformationMessage(`Scan of ${sessionId} started: the CloudTrail lookup and the analysis take a few minutes. The Reports view refreshes on its own.`);
    } catch (error) {
      vscode.window.showErrorMessage(`Failed to start the scan: ${error instanceof Error ? error.message : 'Unknown error'}`);
    }
  });

  // --- settings and server ---

  register('cactus.openWebUI', () => openWebUI());
  register('cactus.openSettings', () => openWebUI('#/settings'));
  register('cactus.openWebUIPage', async () => {
    // The Web UI's pages as its sidebar groups them.
    const items: (vscode.QuickPickItem & { hash?: string })[] = [];
    for (const group of WEB_UI_PAGES) {
      items.push({ label: group.group, kind: vscode.QuickPickItemKind.Separator });
      items.push(...group.pages.map(([label, hash, description]) => ({ label, description, hash })));
    }
    const pick = await vscode.window.showQuickPick(items, { title: 'Open a page of the Web UI' });
    if (pick?.hash) await openWebUI(pick.hash);
  });
  register('cactus.editConfigFile', async () => {
    try {
      const config = await api.getConfig();
      // The server's path: in WSL, with VS Code on Windows (paths.ts).
      const uri = vscode.Uri.file(toClientPath(config.config_path, api.wslDistro));
      if (!config.config_exists) {
        const choice = await vscode.window.showInformationMessage(
          `${config.config_path} does not exist yet (defaults apply). Create it, or use the Web UI settings page.`,
          'Create and open',
          'Open Web UI settings'
        );
        if (choice === 'Open Web UI settings') {
          await vscode.commands.executeCommand('cactus.openSettings');
          return;
        }
        if (choice !== 'Create and open') {
          return;
        }
        await vscode.workspace.fs.writeFile(uri, Buffer.from('# cactus configuration\n# profiles: [default]\n', 'utf-8'));
      }
      await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(uri));
    } catch (error) {
      vscode.window.showErrorMessage(`Cannot open the config file: ${error instanceof Error ? error.message : 'Unknown error'}`);
    }
  });

  register('cactus.startServer', async () => {
    const terminal = vscode.window.createTerminal(serverTerminalOptions('Cactus API', api.wslDistro));
    terminal.sendText('cactus-ui --no-browser');
    terminal.show();
    vscode.window.showInformationMessage('Starting the Cactus API server...');
    setTimeout(() => {
      ws.connect();
      refreshAll();
    }, 5000);
  });

  register('cactus.stopServer', async () => {
    // Disposing right after sendText kills the shell before it runs the command;
    // the terminal stays open so the outcome is visible.
    const terminal = vscode.window.createTerminal(serverTerminalOptions('Cactus', api.wslDistro));
    terminal.sendText('cactus-ui --stop');
    terminal.show();
    vscode.window.showInformationMessage('Stopping the Cactus API server...');
  });

  register('cactus.reconnectWebSocket', () => {
    ws.reconnect();
    vscode.window.showInformationMessage('Reconnecting to Cactus API...');
  });

  // Initial refresh, then periodically
  await refreshAll();
  const refreshInterval = setInterval(refreshAll, 10000);
  context.subscriptions.push(new vscode.Disposable(() => clearInterval(refreshInterval)));

  // The activity analysis runs detached, after the session has ended, so its
  // findings arrive through the notification queue rather than the WebSocket.
  // Only sessions with dangerous actions or a security problem produce one.
  const analysisInterval = setInterval(() => void pollAnalysisNotifications(api, outputChannel), 30000);
  context.subscriptions.push(new vscode.Disposable(() => clearInterval(analysisInterval)));
  void pollAnalysisNotifications(api, outputChannel);

  register('cactus.showAnalysisNotifications', async () => {
    const list = await api.getNotifications(false);
    if (list.notifications.length === 0) {
      vscode.window.showInformationMessage('No activity analysis has flagged anything.');
      return;
    }
    const picked = await vscode.window.showQuickPick(
      list.notifications.map((n) => ({
        label: `$(warning) [${n.severity}] ${n.title}`,
        description: `${n.session_id} · ${new Date(n.time).toLocaleString()}`,
        detail: n.reasons.join(' · '),
        notification: n,
      })),
      { title: 'Cactus: analysis findings', matchOnDetail: true }
    );
    if (picked?.notification.report_path) {
      await openReportFile(picked.notification.report_path, api.wslDistro);
    }
  });

  if (vscode.workspace.getConfiguration('cactus').get('autoStartServer', false) && !(await api.isServerRunning())) {
    await vscode.commands.executeCommand('cactus.startServer');
  }

  outputChannel.appendLine('Cactus extension activated');

  // The integration tests (src/test) read the views as the user sees them. Only
  // under an extension test run: exports are open to every other extension.
  return context.extensionMode === vscode.ExtensionMode.Test
    ? { sessionProvider, permissionProvider, reportProvider, ws }
    : undefined;
}

/**
 * Show what a finished analysis flagged, once per notification.
 *
 * Nothing is shown for a clean session: the queue stays empty, and a toast
 * after every session would be one nobody reads. A notification is marked read
 * as soon as it has been shown, so a slow reader is not nagged on every poll;
 * `cactus.showAnalysisNotifications` lists them again at any time.
 */
async function pollAnalysisNotifications(api: ApiClient, output: vscode.OutputChannel): Promise<void> {
  if (!vscode.workspace.getConfiguration('cactus').get('showAnalysisNotifications', true)) {
    return;
  }
  let list: NotificationList;
  try {
    list = await api.getNotifications(true);
  } catch {
    return; // the server may not be running; this is a convenience, not a feature
  }
  for (const notification of list.notifications) {
    output.appendLine(
      `[analysis] ${notification.severity} ${notification.session_id}: ${notification.reasons.join('; ')}`
    );
    const show = notification.severity === 'critical' || notification.severity === 'high'
      ? vscode.window.showErrorMessage
      : notification.severity === 'info' ? vscode.window.showInformationMessage : vscode.window.showWarningMessage;
    const detail = notification.reasons[0] ?? '';
    // A live-monitor alert is about a running session: the action it may call
    // for is revoking that session's AWS credentials (the container keeps running).
    const monitor = notification.kind === 'monitor';
    // An SSO login about to end: its first reason is "Run: aws sso login --profile ...".
    const command = notification.kind === 'login' && detail.startsWith('Run: ') ? detail.slice(5) : '';
    // Over its budget: what the alert offers (nothing when budget.enforce already acted).
    const budget = notification.kind === 'budget';
    // An agent at its usage limit: resume it when the limit resets, at another time, or (set by itself) cancel it.
    const limit = notification.kind === 'limit';
    const resumeAt = notification.details?.resume_at ? new Date(notification.details.resume_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
    const actions = limit ? (notification.actions?.includes('resume-cancel') ? ['Cancel resume', 'Dismiss']
      : [...(resumeAt ? [`Resume at ${resumeAt}`] : []), 'Resume at…', 'Dismiss'])
      : budget ? [...(notification.actions?.includes('stop') ? ['Stop session'] : []),
      ...(notification.actions?.includes('revoke') ? ['Revoke AWS session'] : []), 'Dismiss']
      : monitor ? ['Revoke AWS session', 'Dismiss']
      : command ? [...(notification.actions?.includes('signin') && notification.details?.profile ? ['Sign in'] : []),
        'Copy command', 'Dismiss']
      : notification.report_path ? ['Open report', 'Dismiss'] : ['Dismiss'];
    void show(`${notification.title}: ${detail}`, ...actions).then(async (choice) => {
      if (choice === 'Sign in' && notification.details?.profile) {
        // `aws sso login` on the server's host (its SSO cache is the one cactus reads); approved in the browser.
        try {
          const started = await api.startSignin(notification.details.profile);
          if (started.url.startsWith('https://')) await vscode.env.openExternal(vscode.Uri.parse(started.url, true));
          vscode.window.showInformationMessage(`Approve the sign-in in the browser${started.code ? ` (code ${started.code})` : ''}: the session renews within a minute.`);
        } catch (e) {
          vscode.window.showErrorMessage(`Could not start the sign-in: ${(e as Error).message}`);
        }
      } else if (choice === 'Copy command') {
        // The AWS CLI to run is the server's (in WSL, with VS Code on Windows): its SSO cache is the one cactus reads.
        await vscode.env.clipboard.writeText(serverCommandLine(command, api.wslDistro));
      } else if (choice === 'Open report' && notification.report_path) {
        await openReportFile(notification.report_path, api.wslDistro);
      } else if (choice === 'Stop session') {
        try {
          await api.stopSession(notification.session_id);
          vscode.window.showInformationMessage(`Session ${notification.session_id} stopped.`);
        } catch (e) {
          vscode.window.showErrorMessage(`Could not stop (a session started from a terminal is stopped there, or with cactus stop): ${(e as Error).message}`);
        }
      } else if (choice?.startsWith('Resume at') || choice === 'Cancel resume') {
        let at: string | null | undefined = notification.details?.resume_at;
        if (choice === 'Resume at…') {
          at = await vscode.window.showInputBox({ title: 'Resume the agent at', prompt: 'HH:MM, +2h, or now', value: resumeAt });
          if (!at) return;
        }
        try {
          const outcome = choice === 'Cancel resume' ? await api.resumeSession(notification.session_id, 'cancel')
            : at?.trim().toLowerCase() === 'now' ? await api.resumeSession(notification.session_id, 'now')
            : await api.resumeSession(notification.session_id, 'schedule', at);
          vscode.window.showInformationMessage(choice === 'Cancel resume' ? 'Resume cancelled.'
            : outcome.local ? `The agent resumes at ${outcome.local}.` : 'Resuming now.');
        } catch (e) {
          vscode.window.showErrorMessage(`Could not set the resume: ${(e as Error).message}`);
        }
      } else if (choice === 'Revoke AWS session') {
        try {
          const result = await api.revokeCredentials(notification.session_id);
          vscode.window.showInformationMessage(result.warnings.length
            ? `AWS credentials revoked, with warnings: ${result.warnings.join('; ')}`
            : `AWS credentials of ${notification.session_id} revoked.`);
        } catch (e) {
          vscode.window.showErrorMessage(`Could not revoke (a session started from a terminal is revoked there): ${(e as Error).message}`);
        }
      }
    });
  }
  if (list.notifications.length > 0) {
    try {
      await api.markNotificationsRead(list.notifications.map((n) => n.id));
    } catch {
      // Shown but not acknowledged: it will be shown again, which is the safe way round.
    }
  }
}

async function openReportFile(path: string, wslDistro: string | undefined): Promise<void> {
  try {
    const document = await vscode.workspace.openTextDocument(vscode.Uri.file(toClientPath(path, wslDistro)));
    await vscode.window.showTextDocument(document, { preview: false });
  } catch {
    vscode.window.showErrorMessage(`Cannot open the report at ${path}.`);
  }
}

async function handleWebSocketEvent(
  event: WSEvent,
  sessionProvider: SessionTreeProvider,
  permissionProvider: PermissionTreeProvider,
  reportProvider: ReportTreeProvider,
  respond: (ref: PermissionRef) => Promise<void>
): Promise<void> {
  const config = vscode.workspace.getConfiguration('cactus');
  const showNotifications = config.get('showPermissionNotifications', true);

  switch (event.type) {
    case 'session_started':
      vscode.window.showInformationMessage(`Session ${event.session_id} started`);
      sessionProvider.refresh();
      break;

    case 'session_stopped':
      sessionProvider.refresh();
      permissionProvider.removeSession(event.session_id);
      reportProvider.refresh();
      break;

    case 'session_error':
      vscode.window.showErrorMessage(`Session ${event.session_id} error: ${event.data.error || 'Unknown error'}`);
      sessionProvider.refresh();
      break;

    case 'permission_request': {
      const request = event.data as unknown as PermissionRequestInfo;
      permissionProvider.addPermission(event.session_id, request);
      sessionProvider.refresh();
      if (showNotifications) {
        const ref: PermissionRef = { sessionId: event.session_id, request };
        const choice = await vscode.window.showWarningMessage(
          request.type === 'network'
            ? `Network request #${request.id} (${(request.hosts || []).join(', ')}): ${request.reason.slice(0, 100)}`
            : request.type === 'git-push'
            ? `Push request #${request.id} (${request.branch}): ${request.reason.slice(0, 100)}`
            : `Permission request #${request.id} (${request.profile}): ${request.reason.slice(0, 100)}`,
          'Answer…',
          'Details'
        );
        if (choice === 'Answer…') {
          await respond(ref);
        } else if (choice === 'Details') {
          await showRequestDetails(ref);
        }
      }
      break;
    }

    case 'permission_responded':
      permissionProvider.removePermission(event.session_id, String(event.data.request_id));
      sessionProvider.refresh();
      break;

    case 'credentials_expiring': {
      const profile = event.data.profile as string;
      const remaining = event.data.expires_in_seconds as number;
      // Sent only when the automatic renewal is late: usually the host's own sign-in for that profile has ended.
      vscode.window.showWarningMessage(`Credentials for ${profile} expire in ${Math.floor(remaining / 60)} minutes and could not be renewed yet: check the host's sign-in for that profile.`);
      break;
    }

    case 'credentials_renewed':
      sessionProvider.refresh();
      break;

    case 'sso_expiring': {
      const remaining = event.data.expires_in_seconds as number;
      const message = event.data.message as string | undefined;
      vscode.window.showWarningMessage(
        message || `AWS SSO login expires in ${Math.floor(remaining / 60)} minutes. Run 'aws sso login' on the host to renew.`,
        'Copy command'
      ).then((choice) => {
        if (choice === 'Copy command') {
          vscode.env.clipboard.writeText('aws sso login');
          vscode.window.showInformationMessage("Copied 'aws sso login' to clipboard");
        }
      });
      break;
    }
  }
}

export function deactivate() {
  outputChannel?.appendLine('Cactus extension deactivated');
}
