/**
 * Remote sessions: on an EC2 instance of an account of their own, going on
 * while this computer is off (src/remote.py). Their cards, a new one in a
 * panel (now or at a time, with what the schedule holds above the cards),
 * the templates new folders start from, and the account's settings (with Set
 * up and Clean up) in Configure.
 *
 * The panel closed without Cancel keeps what it held as a draft (drafts.ts):
 * New opens it again, as does the dock. A card's "Edit and start again"
 * opens it with the options that session started with.
 */

import { useState } from 'react';
import { Button, IconPlus, Modal, PageHeader, PageTabs, s, shortTime, useHashTab } from '../ui';
import { NewSessionForm } from '../components/NewSessionForm';
import { RemoteSessions } from '../components/RemoteSessions';
import { ScheduledJobs } from '../components/ScheduledJobs';
import { ContextBar } from '../components/ContextBar';
import { ConfigureTab } from '../components/ConfigSections';
import { useConfig } from '../configStore';
import { remoteBar, startPanel, type StartChips } from '../bars';
import { discardDraft, getDraft, useReopen } from '../drafts';
import type { StartSessionOptions } from '../types';

interface Panel {
  initial: Partial<StartSessionOptions>;
  chips?: StartChips;
  fromDraft?: boolean;
  title?: string;
}

export function RemotePage() {
  const tab = useHashTab(['sessions', 'templates', 'configure'] as const);
  const store = useConfig();
  // The start panel, opened with what the bars chose (bars.ts), computed once as it opens, or with the draft.
  const [panel, setPanel] = useState<Panel | null>(null);
  const showForm = panel !== null;
  const openNew = () => {
    const draft = getDraft('remote');
    if (draft) setPanel({ initial: draft.initial, chips: draft.chips, fromDraft: true });
    else setPanel(store.config ? startPanel(store.config, store.original, store.choices, 'remote') : { initial: {} });
  };
  useReopen('remote', (draft) => setPanel({ initial: draft.initial, chips: draft.chips, fromDraft: true }));
  const close = () => setPanel(null);  // the draft stays
  const cancel = () => { discardDraft('remote'); setPanel(null); };
  const [refresh, setRefresh] = useState(0);
  const [note, setNote] = useState<string | null>(null);
  const ready = !!store.config?.remote.profile;
  const templates = Object.keys(store.config?.remote.templates ?? {}).length;

  return (
    <div>
      <PageHeader title="Remote sessions" subtitle="On an EC2 instance: they go on while this computer is off.">
        <Button kind="primary" disabled={!ready} title={ready ? undefined : 'Set the account in Configure first'}
          onClick={() => { setNote(null); openNew(); }}><IconPlus />New remote session</Button>
      </PageHeader>

      {store.config && <ContextBar page="remote" label="Defaults of new remote sessions" items={remoteBar(store.config)} />}
      <PageTabs page="remote" label="Remote views" current={tab}
        tabs={[{ id: 'sessions', label: 'Sessions' }, { id: 'templates', label: 'Templates', count: templates }, { id: 'configure', label: 'Configure' }]} />

      {tab === 'configure' ? <ConfigureTab sections={['remote', 'resume-remote']} />
        : tab === 'templates' ? <ConfigureTab sections={['templates']} />
          : <>
            {note && <div role="status" style={s.success}>{note}</div>}
            <ScheduledJobs where="remote" refreshKey={refresh} />
            <RemoteSessions refreshKey={refresh}
              onEdit={ready ? (initial) => { setNote(null); setPanel({ initial: { ...initial, remote: true }, title: 'Edit and start again', fromDraft: false }); } : undefined}
              empty={ready || !store.config
                ? <div style={s.empty}>No remote sessions.</div>
                : <div style={{ ...s.card, ...s.empty }}>Off: set the account in <a href="#/remote/configure">Configure</a>.</div>} />
          </>}

      {showForm && (
        <Modal title={panel?.title ?? (panel?.fromDraft ? 'New remote session (draft)' : 'New remote session')} side width={780} onClose={close}>
          <NewSessionForm
            where="remote"
            initialOptions={panel?.initial}
            chips={panel?.chips}
            draft={{ kind: 'remote', fromDraft: panel?.fromDraft }}
            onStarted={close}
            onRemoteStarted={() => { close(); setRefresh((n) => n + 1); window.location.hash = '#/remote'; }}
            onCancel={cancel}
            onScheduled={(job, local) => {
              close();
              setNote(`The remote session starts at ${local ?? shortTime(job.at)}.`);
              setRefresh((n) => n + 1);
            }}
          />
        </Modal>
      )}
    </div>
  );
}
