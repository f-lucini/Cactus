/**
 * The mobile channel (Telegram): pairing, the authenticator, the companion
 * and the session bots in Status (ChannelSetup), what reaches the phone in
 * the bar and in Configure.
 */

import { PageHeader, PageTabs, useHashTab } from '../ui';
import { ChannelSetup } from '../components/ChannelSetup';
import { ContextBar } from '../components/ContextBar';
import { ConfigLoading, ConfigureTab } from '../components/ConfigSections';
import { useConfig } from '../configStore';
import { mobileBar } from '../bars';

export function MobilePage() {
  const tab = useHashTab(['status', 'configure'] as const);
  const store = useConfig();
  const c = store.config?.channel;
  return (
    <div>
      <PageHeader title="Mobile" subtitle="Notifications, answers and AWS sign-in on your phone. Experimental." />
      {store.config && <ContextBar page="mobile" forSessions={false} label="What reaches the phone" items={mobileBar(store.config)} />}
      <PageTabs page="mobile" label="Mobile views" current={tab}
        tabs={[{ id: 'status', label: 'Status' }, { id: 'configure', label: 'Configure' }]} />
      {tab === 'configure' ? <ConfigureTab sections={['channel']} /> : !c ? <ConfigLoading /> : (
        <ChannelSetup paired={!!c.paired} authenticator={!!c.authenticator} authenticatorStarts={!!c.authenticator_starts}
          companionPaired={!!c.companion_paired} sessionBots={c.session_bots ?? []} qrencode={c.qrencode !== false} />
      )}
    </div>
  );
}
