/**
 * What holds a session in besides its AWS permissions: the container's
 * network, git (what the agent may push back), and the tools the agent may
 * call. All of it is configuration: the bar holds the main switches, each
 * tab a section.
 */

import { PageHeader, PageTabs, useHashTab } from '../ui';
import { ContextBar } from '../components/ContextBar';
import { ConfigureTab } from '../components/ConfigSections';
import { useConfig } from '../configStore';
import { guardrailsBar } from '../bars';

export function GuardrailsPage() {
  const tab = useHashTab(['network', 'git', 'tools'] as const);
  const store = useConfig();
  return (
    <div>
      <PageHeader title="Guardrails" subtitle="The container's network, git, and the agent's tools." />
      {store.config && <ContextBar page="guardrails" label="Guardrails" items={guardrailsBar(store.config)} />}
      <PageTabs page="guardrails" label="Guardrails views" current={tab}
        tabs={[{ id: 'network', label: 'Network' }, { id: 'git', label: 'Git' }, { id: 'tools', label: "Agent's tools" }]} />
      <ConfigureTab sections={[tab]} />
    </div>
  );
}
