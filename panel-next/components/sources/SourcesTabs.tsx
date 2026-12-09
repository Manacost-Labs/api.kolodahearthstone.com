'use client';
import { sourceTab, sourceTabHref, sourceTabs } from '@/lib/navigation';
import { Tabs } from '../varylo-ui/navigation/Tabs';
import { useWorkspaceNavigation } from '../WorkspaceNavigation';

/** Tabs of the page «Источники данных»; every tab is its own address (`/?action=sources&tab=…`). */
export function SourcesTabs({ tab }: { tab: string }) {
  const { navigate } = useWorkspaceNavigation();
  return (
    <Tabs
      className="stats-tabs sources-tabs"
      variant="pills"
      label="Источники данных"
      value={sourceTab(tab)}
      onValueChange={key => navigate(sourceTabHref(sourceTab(key)))}
      items={sourceTabs.map(({ key, label }) => ({ value: key, label }))}
    />
  );
}
