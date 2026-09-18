/**
 * VS Code extension entry point for claude-session.
 * 
 * Provides TreeView navigation for sessions, permission requests, and reports,
 * with native VS Code notifications for permission requests.
 */

import * as vscode from 'vscode';
import { ApiClient } from './api';
import { WebSocketClient } from './websocket';
import { SessionTreeProvider, SessionTreeItem } from './sessionTreeProvider';
import { PermissionTreeProvider, PermissionTreeItem } from './permissionTreeProvider';
import { ReportTreeProvider, ReportTreeItem } from './reportTreeProvider';
import type { PermissionRequestInfo, WSEvent } from './types';

let outputChannel: vscode.OutputChannel;

export async function activate(context: vscode.ExtensionContext) {
  outputChannel = vscode.window.createOutputChannel('Claude Session');
  context.subscriptions.push(outputChannel);

  const api = new ApiClient();
  const ws = new WebSocketClient();

  // Tree providers
  const sessionProvider = new SessionTreeProvider(api);
  const permissionProvider = new PermissionTreeProvider(api);
  const reportProvider = new ReportTreeProvider(api);

  // Register tree views
  context.subscriptions.push(
    vscode.window.registerTreeDataProvider('claudeSession.sessions', sessionProvider),
    vscode.window.registerTreeDataProvider('claudeSession.permissions', permissionProvider),
    vscode.window.registerTreeDataProvider('claudeSession.reports', reportProvider)
  );

  // Handle WebSocket events
  context.subscriptions.push(
    ws.onEvent((event) => handleWebSocketEvent(event, sessionProvider, permissionProvider, api))
  );

  // Connect WebSocket
  ws.connect();
  context.subscriptions.push(new vscode.Disposable(() => ws.disconnect()));

  // Refresh command
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeSession.refresh', async () => {
      await refreshAll(api, sessionProvider, permissionProvider, reportProvider);
    })
  );

  // Start session command
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeSession.startSession', async () => {
      const workspace = await vscode.window.showInputBox({
        prompt: 'Enter the workspace path',
        placeHolder: '/path/to/project',
        value: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath,
      });

      if (!workspace) {
        return;
      }

      const launchIde = await vscode.window.showQuickPick(
        [
          { label: 'Yes', description: 'Open VS Code in the container', value: true },
          { label: 'No', description: 'Just start the session', value: false },
        ],
        { placeHolder: 'Open VS Code in the container?' }
      );

      try {
        const result = await api.startSession(workspace, {
          launchIde: launchIde?.value ?? true,
        });
        vscode.window.showInformationMessage(`Session ${result.session_id} starting...`);
        
        // Subscribe to this session's events
        ws.subscribe(result.session_id);
        
        await refreshAll(api, sessionProvider, permissionProvider, reportProvider);
      } catch (error) {
        vscode.window.showErrorMessage(
          `Failed to start session: ${error instanceof Error ? error.message : 'Unknown error'}`
        );
      }
    })
  );

  // Stop session command
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeSession.stopSession', async (item?: SessionTreeItem | string) => {
      const sessionId = typeof item === 'string' ? item : item?.session?.session_id;
      
      if (!sessionId) {
        vscode.window.showErrorMessage('No session selected');
        return;
      }

      const confirm = await vscode.window.showWarningMessage(
        `Stop session ${sessionId}?`,
        { modal: true },
        'Stop'
      );

      if (confirm !== 'Stop') {
        return;
      }

      try {
        await api.stopSession(sessionId);
        vscode.window.showInformationMessage(`Session ${sessionId} stopping...`);
        await refreshAll(api, sessionProvider, permissionProvider, reportProvider);
      } catch (error) {
        vscode.window.showErrorMessage(
          `Failed to stop session: ${error instanceof Error ? error.message : 'Unknown error'}`
        );
      }
    })
  );

  // View session command
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeSession.viewSession', async (sessionId: string) => {
      try {
        const detail = await api.getSession(sessionId);
        
        // Show session details in a quick pick (or could open a webview)
        const items: vscode.QuickPickItem[] = [
          { label: 'Session ID', description: detail.session_id },
          { label: 'Status', description: detail.status },
          { label: 'Workspace', description: detail.workspace || 'Unknown' },
          { label: 'Profiles', description: detail.profiles.map(p => p.name).join(', ') || 'None' },
        ];

        if (detail.start_time) {
          items.push({ label: 'Started', description: new Date(detail.start_time).toLocaleString() });
        }

        for (const [profile, cred] of Object.entries(detail.credentials)) {
          const remaining = cred.expires_in_seconds 
            ? `(${Math.floor(cred.expires_in_seconds / 60)}m remaining)` 
            : '';
          items.push({
            label: `Credentials: ${profile}`,
            description: `${cred.status} ${remaining}`,
          });
        }

        if (detail.pending_permissions.length > 0) {
          items.push({
            label: `⚠️ Pending Permissions`,
            description: `${detail.pending_permissions.length} request(s)`,
          });
        }

        await vscode.window.showQuickPick(items, {
          title: `Session ${sessionId}`,
          canPickMany: false,
        });
      } catch (error) {
        vscode.window.showErrorMessage(
          `Failed to load session: ${error instanceof Error ? error.message : 'Unknown error'}`
        );
      }
    })
  );

  // Approve permission command
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeSession.approvePermission', async (item?: PermissionTreeItem | { sessionId: string; requestId: string }) => {
      const sessionId = item instanceof PermissionTreeItem ? item.sessionId : item?.sessionId;
      const requestId = item instanceof PermissionTreeItem ? item.request?.id : item?.requestId;

      if (!sessionId || !requestId) {
        vscode.window.showErrorMessage('No permission request selected');
        return;
      }

      const action = await vscode.window.showQuickPick(
        [
          { label: 'Approve (this session)', value: 'approve' as const },
          { label: 'Always (this workspace)', value: 'always' as const },
        ],
        { placeHolder: 'Choose approval scope' }
      );

      if (!action) {
        return;
      }

      try {
        await api.respondToPermission(sessionId, requestId, action.value);
        vscode.window.showInformationMessage(`Permission request #${requestId} approved`);
        permissionProvider.removePermission(sessionId, requestId);
      } catch (error) {
        vscode.window.showErrorMessage(
          `Failed to approve: ${error instanceof Error ? error.message : 'Unknown error'}`
        );
      }
    })
  );

  // Deny permission command
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeSession.denyPermission', async (item?: PermissionTreeItem | { sessionId: string; requestId: string }) => {
      const sessionId = item instanceof PermissionTreeItem ? item.sessionId : item?.sessionId;
      const requestId = item instanceof PermissionTreeItem ? item.request?.id : item?.requestId;

      if (!sessionId || !requestId) {
        vscode.window.showErrorMessage('No permission request selected');
        return;
      }

      try {
        await api.respondToPermission(sessionId, requestId, 'deny');
        vscode.window.showInformationMessage(`Permission request #${requestId} denied`);
        permissionProvider.removePermission(sessionId, requestId);
      } catch (error) {
        vscode.window.showErrorMessage(
          `Failed to deny: ${error instanceof Error ? error.message : 'Unknown error'}`
        );
      }
    })
  );

  // View report command
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeSession.viewReport', async (item?: ReportTreeItem | string) => {
      const sessionId = typeof item === 'string' ? item : item?.report?.session_id;

      if (!sessionId) {
        vscode.window.showErrorMessage('No session selected');
        return;
      }

      try {
        const report = await api.getReportContent(sessionId);
        
        // Open in a new untitled document
        const doc = await vscode.workspace.openTextDocument({
          content: report.markdown,
          language: 'markdown',
        });
        await vscode.window.showTextDocument(doc, { preview: true });
      } catch (error) {
        vscode.window.showErrorMessage(
          `Failed to load report: ${error instanceof Error ? error.message : 'Unknown error'}`
        );
      }
    })
  );

  // Generate report command
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeSession.generateReport', async (item?: ReportTreeItem | string) => {
      const sessionId = typeof item === 'string' ? item : item?.report?.session_id;

      if (!sessionId) {
        vscode.window.showErrorMessage('No session selected');
        return;
      }

      try {
        await api.generateReport(sessionId);
        vscode.window.showInformationMessage(
          `Report generation started for ${sessionId}. This may take several minutes.`
        );
      } catch (error) {
        vscode.window.showErrorMessage(
          `Failed to generate report: ${error instanceof Error ? error.message : 'Unknown error'}`
        );
      }
    })
  );

  // Open Web UI command
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeSession.openWebUI', async () => {
      const config = vscode.workspace.getConfiguration('claudeSession');
      const apiUrl = config.get('apiUrl', 'http://127.0.0.1:8420');
      await vscode.env.openExternal(vscode.Uri.parse(apiUrl));
    })
  );

  // Start server command
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeSession.startServer', async () => {
      const terminal = vscode.window.createTerminal('claude-session API');
      terminal.sendText('claude-session-api');
      terminal.show();
      vscode.window.showInformationMessage('Starting claude-session API server...');
    })
  );

  // Stop server command
  context.subscriptions.push(
    vscode.commands.registerCommand('claudeSession.stopServer', async () => {
      const terminal = vscode.window.createTerminal('claude-session');
      terminal.sendText('claude-session-ui --stop');
      terminal.dispose();
      vscode.window.showInformationMessage('Stopping claude-session API server...');
    })
  );

  // Initial refresh
  await refreshAll(api, sessionProvider, permissionProvider, reportProvider);

  // Auto-refresh periodically
  const refreshInterval = setInterval(async () => {
    await refreshAll(api, sessionProvider, permissionProvider, reportProvider);
  }, 10000); // Every 10 seconds

  context.subscriptions.push(new vscode.Disposable(() => clearInterval(refreshInterval)));

  outputChannel.appendLine('Claude Session extension activated');
}

async function refreshAll(
  api: ApiClient,
  sessionProvider: SessionTreeProvider,
  permissionProvider: PermissionTreeProvider,
  reportProvider: ReportTreeProvider
): Promise<void> {
  try {
    const sessions = await api.getSessions();
    sessionProvider.refresh();
    await permissionProvider.loadPermissions(sessions);
    reportProvider.refresh();
  } catch (error) {
    outputChannel.appendLine(`Refresh error: ${error}`);
  }
}

async function handleWebSocketEvent(
  event: WSEvent,
  sessionProvider: SessionTreeProvider,
  permissionProvider: PermissionTreeProvider,
  api: ApiClient
): Promise<void> {
  const config = vscode.workspace.getConfiguration('claudeSession');
  const showNotifications = config.get('showPermissionNotifications', true);

  switch (event.type) {
    case 'session_started':
      vscode.window.showInformationMessage(`Session ${event.session_id} started`);
      sessionProvider.refresh();
      break;

    case 'session_stopped':
      sessionProvider.refresh();
      break;

    case 'session_error':
      vscode.window.showErrorMessage(
        `Session ${event.session_id} error: ${event.data.error || 'Unknown error'}`
      );
      sessionProvider.refresh();
      break;

    case 'permission_request':
      const request = event.data as unknown as PermissionRequestInfo;
      permissionProvider.addPermission(event.session_id, request);
      
      if (showNotifications) {
        showPermissionNotification(event.session_id, request);
      }
      break;

    case 'permission_responded':
      const requestId = event.data.request_id as string;
      permissionProvider.removePermission(event.session_id, requestId);
      break;

    case 'credentials_expiring':
      const profile = event.data.profile as string;
      const remaining = event.data.expires_in_seconds as number;
      vscode.window.showWarningMessage(
        `Credentials for ${profile} expiring in ${Math.floor(remaining / 60)} minutes`
      );
      break;

    case 'credentials_renewed':
      sessionProvider.refresh();
      break;
  }
}

async function showPermissionNotification(
  sessionId: string,
  request: PermissionRequestInfo
): Promise<void> {
  const actions = Array.isArray(request.statements[0]?.Action)
    ? request.statements[0].Action.join(', ')
    : request.statements[0]?.Action || 'Unknown';

  const result = await vscode.window.showWarningMessage(
    `Permission Request: ${request.reason.slice(0, 100)}`,
    { modal: false },
    'Approve',
    'Deny',
    'View Details'
  );

  switch (result) {
    case 'Approve':
      await vscode.commands.executeCommand('claudeSession.approvePermission', {
        sessionId,
        requestId: request.id,
      });
      break;
    case 'Deny':
      await vscode.commands.executeCommand('claudeSession.denyPermission', {
        sessionId,
        requestId: request.id,
      });
      break;
    case 'View Details':
      // Focus the permissions view
      await vscode.commands.executeCommand('claudeSession.permissions.focus');
      break;
  }
}

export function deactivate() {
  outputChannel?.appendLine('Claude Session extension deactivated');
}
