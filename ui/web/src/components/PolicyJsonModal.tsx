/**
 * Paste or type an inline IAM policy. It is validated and saved by the API
 * under ~/.cactus/policies, and the resulting path is what --policy-file
 * takes, so the equivalent command stays exact and re-runnable.
 */

import { useId, useState } from 'react';
import * as api from '../api';
import { Button, Modal, s } from '../ui';
import { PathInput } from './PathPicker';

/** A --policy-file input: the path, Browse…, and a `{ }` button to paste a policy instead. */
export function InlinePolicyInput({ id, value, onChange, title, disabled, placeholder }: {
  id?: string; value: string; onChange: (v: string) => void; title: string;
  /** What applies when it is empty ("For all profiles"' file, on a profile's row). */
  placeholder?: string;
  /** Shown, but nothing to choose: a profile that takes no session policy. */
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div style={{ ...s.row }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <PathInput id={id} value={value} onChange={onChange} mode="file" placeholder={placeholder || '/path/to/policy.json'} title={title} disabled={disabled} />
      </div>
      <Button small onClick={() => setOpen(true)} disabled={disabled} title="Paste a policy document instead of choosing a file" style={{ ...s.mono, fontWeight: 700 }}>
        {'{ }'}
      </Button>
      {open && (
        <PolicyJsonModal
          title={title}
          onSaved={(path) => {
            onChange(path);
            setOpen(false);
          }}
          onClose={() => setOpen(false)}
        />
      )}
    </div>
  );
}

const TEMPLATE = `{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:ListBucket"],
      "Resource": "arn:aws:s3:::my-bucket"
    }
  ]
}`;

export function PolicyJsonModal({ title, onSaved, onClose }: { title: string; onSaved: (path: string) => void; onClose: () => void }) {
  const nameId = useId();
  const [name, setName] = useState('');
  const [content, setContent] = useState(TEMPLATE);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const saved = await api.savePolicyFile(content, name.trim() || undefined);
      onSaved(saved.path);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the policy');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal title={title} onClose={onClose} width={640}>
      <div style={{ ...s.row, marginBottom: 8 }}>
        <label htmlFor={nameId} style={{ ...s.label, marginBottom: 0, whiteSpace: 'nowrap' }}>File name</label>
        <input id={nameId} style={{ ...s.input, ...s.mono }} placeholder="my-policy (optional; a hash of the content otherwise)" value={name} onChange={(e) => setName(e.target.value)} />
      </div>
      <textarea
        aria-label="Policy document (JSON)"
        style={{ ...s.input, ...s.mono, minHeight: 280, resize: 'vertical' }}
        value={content}
        spellCheck={false}
        onChange={(e) => setContent(e.target.value)}
      />
      <div style={s.hint}>
        Saved as <code style={s.mono}>~/.cactus/policies/&lt;name&gt;.json</code> and passed as <code style={s.mono}>--policy-file</code>. Allow and Deny statements; the tool's own denies go in a separate guard layer, and the session policy layer (the named policies, this file and grants) must fit 2048 characters.
      </div>
      {error && <div style={{ ...s.error, marginTop: 8 }}>{error}</div>}
      <div style={{ ...s.row, justifyContent: 'flex-end', marginTop: 12 }}>
        <Button onClick={onClose}>Cancel</Button>
        <Button kind="primary" onClick={save} disabled={saving || !content.trim()}>{saving ? 'Saving…' : 'Save and use'}</Button>
      </div>
    </Modal>
  );
}
