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

export function describeStatement(s: PermissionStatement): string {
  const list = (v?: string | string[]) => (v === undefined ? '' : (Array.isArray(v) ? v : [v]).join(', '));
  const actions = s.Action !== undefined ? list(s.Action) : `everything except ${list(s.NotAction)}`;
  const resources = s.Resource !== undefined ? list(s.Resource) : `everything except ${list(s.NotResource)}`;
  return `${s.Effect === 'Deny' ? 'DENY ' : ''}${actions} → ${resources}`;
}

export async function showRequestDetails(ref: PermissionRef): Promise<void> {
  const r = ref.request;
  const network = r.type === 'network';
  const push = r.type === 'git-push';
  const lines = [
    `# ${network ? 'Network' : push ? 'Push' : 'Permission'} request #${r.id}`,
    '',
    `- Session: ${ref.sessionId}`,
    network ? '- Egress allowlist: HTTPS on port 443' : push ? `- Branch: ${r.branch} → your repository` : `- Profile: ${r.profile}`,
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
  if (r.remove && r.remove.length > 0) {
    lines.push('## Given back by the agent', '', 'Taken away when you approve: new credentials without them; copies of the earlier ones stay valid until they expire (on a cactus role, revoked).', '',
      ...r.remove.map((g) => `- #${g.id} (${g.scope}): ${g.statements.map(describeStatement).join('; ')}`), '');
  }
  if (r.analysis?.status === 'running') {
    lines.push('## Analysis (AI review, IAM Access Analyzer)', '', '⏳ Checking the statements… refresh the view for the findings.', '');
  } else if (r.analysis?.status === 'done' && (r.analysis.lines?.length || r.analysis.fixed_statements)) {
    // A review the model refused, wholly or in part, stands out from the other lines.
    lines.push('## Analysis (AI review, IAM Access Analyzer)', '',
      ...(r.analysis.lines || []).map((l) => (/^AI REVIEW (REFUSED|PARTIAL):/.test(l) ? `- ⚠️ ${l}` : `- ${l}`)), '');
    if (r.analysis.fixed_statements) {
      lines.push('Suggested correction (use it with "Edit the statements first"):', '', '```json',
        JSON.stringify(r.analysis.fixed_statements, null, 2), '```', '');
    }
  }
  if (network) {
    lines.push('## Hosts to allow', '', ...(r.hosts || []).map((h) => `- \`${h}\``), '');
  }
  if (push) {
    lines.push('## Commits', '', ...(r.commits || []).map((c) => `- \`${c}\``), '', '## Diff', '', '```diff', r.diff || '', '```', '');
  }
  if (r.statements.length > 0) {
    lines.push('## Statements', '', '```json', JSON.stringify(r.statements, null, 2), '```', '');
  }
  const doc = await vscode.workspace.openTextDocument({ content: lines.join('\n'), language: 'markdown' });
  await vscode.window.showTextDocument(doc, { preview: true, viewColumn: vscode.ViewColumn.Beside });
}

/** Ask how to answer (approve / always / edit first / deny) and send the answer. Returns the action sent, if any. */
export type AnswerPreset = PermissionAction | 'edit';

export async function answerRequest(api: ApiClient, ref: PermissionRef, preset?: AnswerPreset): Promise<PermissionAction | undefined> {
  const r = ref.request;
  let action: PermissionAction | 'edit' | undefined = preset;
  const network = r.type === 'network';
  const push = r.type === 'git-push';
  if (!action) {
    const answers = [
      { label: '$(check) Approve for this session', description: 'y', value: 'approve' as const },
      { label: '$(pin) Always: this and every future session on this workspace', description: 'a', value: 'always' as const },
      { label: '$(edit) Edit the statements first…', description: 'e', value: 'edit' as const },
      { label: '$(close) Deny', description: 'n', value: 'deny' as const },
    ];
    const pick = await vscode.window.showQuickPick(
      push ? answers.filter((a) => a.value === 'approve' || a.value === 'deny')
        : network ? answers.filter((a) => a.value !== 'edit') : answers,
      {
        title: push ? `Push request #${r.id}: ${r.branch}` : network ? `Network request #${r.id}: ${(r.hosts || []).join(', ')}` : `Permission request #${r.id} (${r.profile})`,
        placeHolder: `${r.reason.slice(0, 80)} — ${push ? `${(r.commits || []).length} commit(s)` : network ? `${(r.hosts || []).length} host(s)` : `${r.statements.length} statement(s)`}${r.warnings.length ? `, ${r.warnings.length} warning(s)` : ''}`,
      }
    );
    if (!pick) {
      return undefined;
    }
    action = pick.value;
  }

  let edited: PermissionStatement[] | undefined;
  if (action === 'edit') {
    // Start from Access Analyzer's correction when it offered one.
    const start = r.analysis?.fixed_statements || r.statements;
    const doc = await vscode.workspace.openTextDocument({ content: JSON.stringify(start, null, 2) + '\n', language: 'json' });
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
