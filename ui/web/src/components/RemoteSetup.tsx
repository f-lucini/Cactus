/**
 * Set up (Settings › Remote): what remote sessions need in the remote
 * account, made once rather than at a first start (src/remotesetup.py). The
 * network, the security group and the EC2 Instance Connect Endpoint cost
 * nothing and are kept. What costs is unticked by default: unticked, the NAT
 * gateway and the disk key are made for each session and deleted after it,
 * and each instance installs the tools itself instead of starting from an
 * image. The image's agents and tools start from the settings and can be
 * changed. Nothing is made before the user confirms; the job's lines show as
 * the terminal would print them.
 */

import { useCallback, useEffect, useState } from 'react';

import * as api from '../api';
import { Button, Modal, colors, s } from '../ui';

const AGENTS: [string, string][] = [['claude-code', 'Claude Code'], ['codex', 'Codex'], ['editor', "The editor's own CLI (Kiro, Cursor)"]];

export function RemoteSetup() {
  const [open, setOpen] = useState(false);
  const [state, setState] = useState<api.RemoteSetupState | null>(null);
  const [choice, setChoice] = useState<api.RemoteSetupChoice | null>(null);
  const [tools, setTools] = useState('');
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (fresh: boolean) => {
    try {
      const found = await api.getRemoteSetup();
      setState(found);
      if (fresh) {
        setChoice({ network: found.defaults.network, keep_nat: !!found.network?.nat_kept, keep_disk_key: !!found.disk_key,
          image: false, agents: found.defaults.agents, tools: found.defaults.tools });
        setTools(found.defaults.tools.join(', '));
      }
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  const running = !!state?.job?.running;
  useEffect(() => {
    if (!open || !running) return;
    const timer = window.setInterval(() => { void load(false); }, 3000);
    return () => window.clearInterval(timer);
  }, [open, running, load]);

  const start = async () => {
    if (!choice) return;
    setError(null);
    try {
      await api.runRemoteSetup({ ...choice, tools: tools.split(',').map((x) => x.trim()).filter(Boolean) });
      await load(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const set = (patch: Partial<api.RemoteSetupChoice>) => setChoice((c) => (c ? { ...c, ...patch } : c));
  const radio = (value: string, label: React.ReactNode) => (
    <label style={{ display: 'flex', gap: 6, alignItems: 'baseline', marginBottom: 4 }}>
      <input type="radio" name="remote-network" checked={choice?.network === value} onChange={() => set({ network: value })} />
      <span>{label}</span>
    </label>
  );
  const box = (checked: boolean, onChange: (v: boolean) => void, label: React.ReactNode, hint: string) => (
    <label style={{ display: 'flex', gap: 6, alignItems: 'baseline', marginBottom: 6 }}>
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span>{label} <span style={{ ...s.hint, display: 'inline' }}>{hint}</span></span>
    </label>
  );

  return (
    <>
      <Button kind="link" small onClick={() => { setOpen(true); void load(true); }}>Set up…</Button>
      {open && (
        <Modal title="Set up the remote account" onClose={() => setOpen(false)} width={680}>
          {!state && !error && <p style={s.hint}>Looking…</p>}
          {state && choice && (
            <div style={{ fontSize: 13.5 }}>
              <p style={{ ...s.muted, marginBottom: 10 }}>
                Profile <code style={s.mono}>{state.profile}</code>, {state.region || 'its region'}. Made once and kept,
                free: the security group and the VPC's EC2 Instance Connect Endpoint. No folder, credential or login goes
                into anything made here: each session brings its own.
              </p>
              <div style={{ fontWeight: 600, margin: '6px 0' }}>Network</div>
              {state.subnet && radio('config', <>Your subnet <code style={s.mono}>{state.subnet}</code> (config default)</>)}
              {radio('public', <>A VPC of cactus's, public: the instance gets a public address while it runs, closed to the internet. Free.</>)}
              {radio('private', <>A VPC of cactus's, private: the instance's way out is a NAT gateway.</>)}
              {state.network && <div style={s.hint}>cactus's {state.network.kind} network exists: {state.network.vpc} ({state.network.subnet}).</div>}
              {choice.network === 'private' && box(choice.keep_nat, (v) => set({ keep_nat: v }), 'Keep the NAT gateway',
                'billed by the hour and by the GB, plus its Elastic IP. Unticked: made at each start, deleted once the work is back.')}
              <div style={{ fontWeight: 600, margin: '10px 0 6px' }}>What costs (unticked: made for each session, deleted after it)</div>
              {box(choice.keep_disk_key, (v) => set({ keep_disk_key: v }), 'Keep a disk key',
                'about 1 USD a month. Unticked: each session gets a KMS key of its own, deleted with its instance.')}
              {box(choice.image, (v) => set({ image: v }), state.image ? `Build the image again (now ${state.image.id})` : 'Build an image (AMI) with the tools preinstalled',
                'its snapshot is billed by the GB-month; an instance runs about 30 minutes to build it. Unticked: each instance installs Docker, the tools and the tools image at its start (some minutes).')}
              {choice.image && (
                <div style={{ margin: '0 0 8px 22px' }}>
                  <div style={s.hint}>Its tools images, from your settings:</div>
                  {AGENTS.map(([value, label]) => (
                    <label key={value} style={{ marginRight: 12 }}>
                      <input type="checkbox" checked={choice.agents.includes(value)}
                        onChange={(e) => set({ agents: e.target.checked ? [...choice.agents, value] : choice.agents.filter((a) => a !== value) })} /> {label}
                    </label>
                  ))}
                  <div style={{ ...s.row, marginTop: 6 }}>
                    <span style={s.hint}>tools</span>
                    <input aria-label="Tools of the image" style={{ ...s.input, ...s.mono, maxWidth: 360 }} value={tools}
                      placeholder="from the settings" onChange={(e) => setTools(e.target.value)} />
                  </div>
                </div>
              )}
            </div>
          )}
          {state?.job && (state.job.running || state.job.lines.length > 0) && (
            <pre style={{ ...s.pre, maxHeight: 200, overflow: 'auto', fontSize: 11.5 }}>
              {state.job.lines.slice(-20).join('\n')}{state.job.running ? '\n…' : ''}
            </pre>
          )}
          {state?.job?.error && <div style={{ ...s.hint, color: colors.danger }}>{state.job.error}</div>}
          {error && <div style={{ ...s.hint, color: colors.danger }}>{error}</div>}
          <div style={{ ...s.row, justifyContent: 'flex-end', marginTop: 10 }}>
            <Button onClick={() => setOpen(false)}>Close</Button>
            <Button kind="primary" disabled={!choice || running || (choice.image && choice.agents.length === 0)} onClick={start}>
              {running ? 'Setting up…' : 'Set up'}
            </Button>
          </div>
        </Modal>
      )}
    </>
  );
}
