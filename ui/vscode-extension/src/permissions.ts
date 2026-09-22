/**
 * Answering a `cactus-perm` request from VS Code: the terminal's y / a / e / n.
 *
 * "Edit" opens the statements as a JSON document; the answer is taken from
 * the document when the user picks Approve or Always in the prompt that
 * stays open next to it.
 */

import * as vscode from 'vscode';
import { ApiClient } from './api';
import type { PermissionAction, PermissionRequestInfo, PermissionStatement } from './types';

export interface PermissionRef {
  sessionId: string;
  request: PermissionRequestInfo;
}

export async function showRequestDetails(ref: PermissionRef): Promise<void> {
  const r = ref.request;
  const lines = [
    `# Permission request #${r.id}`,
    '',
    `- Session: ${ref.sessionId}`,
    `- Profile: ${r.profile}`,
    `- Received: ${new Date(r.received_at).toLocaleString()}`,
    '',
    '## Reason',
    '',
    r.reason,
    '',
  ];
  if (r.expected_calls.length > 0) {
    lines.push('## Expected calls', '', ...r.expected_calls.map((c) => `- \`${c}\``), '');
  }
  if (r.warnings.length > 0) {
    lines.push('## Warnings', '', ...r.warnings.map((w) => `- ⚠️ ${w}`), '');
  }
  lines.push('## Statements', '', '```json', JSON.stringify(r.statements, null, 2), '```', '');
  const doc = await vscode.workspace.openTextDocument({ content: lines.join('\n'), language: 'markdown' });
  await vscode.window.showTextDocument(doc, { preview: true, viewColumn: vscode.ViewColumn.Beside });
}

/** Ask how to answer (approve / always / edit first / deny) and send the answer. Returns the action sent, if any. */
export type AnswerPreset = PermissionAction | 'edit';

export async function answerRequest(api: ApiClient, ref: PermissionRef, preset?: AnswerPreset): Promise<PermissionAction | undefined> {
  const r = ref.request;
  let action: PermissionAction | 'edit' | undefined = preset;
  if (!action) {
    const pick = await vscode.window.showQuickPick(
      [
        { label: '$(check) Approve for this session', description: 'y', value: 'approve' as const },
        { label: '$(pin) Always: this and every future session on this workspace', description: 'a', value: 'always' as const },
        { label: '$(edit) Edit the statements first…', description: 'e', value: 'edit' as const },
        { label: '$(close) Deny', description: 'n', value: 'deny' as const },
      ],
      {
        title: `Permission request #${r.id} (${r.profile})`,
        placeHolder: `${r.reason.slice(0, 80)} — ${r.statements.length} statement(s)${r.warnings.length ? `, ${r.warnings.length} warning(s)` : ''}`,
      }
    );
    if (!pick) {
      return undefined;
    }
    action = pick.value;
  }

  let edited: PermissionStatement[] | undefined;
  if (action === 'edit') {
    const doc = await vscode.workspace.openTextDocument({ content: JSON.stringify(r.statements, null, 2) + '\n', language: 'json' });
    await vscode.window.showTextDocument(doc, { preview: false, viewColumn: vscode.ViewColumn.Beside });
    const choice = await vscode.window.showInformationMessage(
      `Edit the statements of request #${r.id} in the editor, then choose how to grant them (Allow statements only; the agent is told what changed).`,
      { modal: false },
      'Approve edited (session)',
      'Always (edited)',
      'Deny',
      'Cancel'
    );
    if (!choice || choice === 'Cancel') {
      return undefined;
    }
    if (choice === 'Deny') {
      action = 'deny';
    } else {
      try {
        const parsed = JSON.parse(doc.getText());
        if (!Array.isArray(parsed)) {
          throw new Error('the statements must be a JSON array');
        }
        edited = parsed as PermissionStatement[];
      } catch (e) {
        vscode.window.showErrorMessage(`Edited statements are not valid JSON: ${e instanceof Error ? e.message : e}`);
        return undefined;
      }
      action = choice.startsWith('Always') ? 'always' : 'approve';
    }
  }

  await api.respondToPermission(ref.sessionId, r.id, action, edited);
  return action;
}
