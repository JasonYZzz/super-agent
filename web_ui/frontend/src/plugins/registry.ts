/**
 * Interactive plugins: tools the service parks for a card in this browser.
 *
 * A plugin names its tools here; the service registers the same names as
 * external tools for a conversation. While one of those calls is pending,
 * `PluginPendingCard` hands the card its `PluginHost`.
 */

import { lazy, type ComponentType, type LazyExoticComponent } from 'react';

import { confirmHistory, previewHistory } from './ppt-master/history';
import type { PluginCardProps } from './types';
import type { ToolRenderer } from '@/components/chat/tool-renderers/types';

const cards = () => import('./ppt-master/cards');

export interface PluginTool {
	plugin: string;
	/** The model-facing tool name; it is how a pending call finds its card. */
	name: string;
	displayNameKey: string;
	displayDescriptionKey: string;
	/** The card loads on first use: a conversation without it never pays for it. */
	Component: LazyExoticComponent<ComponentType<PluginCardProps>>;
	/** Text sent from the composer while the card waits goes to the card as a note. */
	takesNotes?: boolean;
	historyRenderer?: ToolRenderer;
}

export const PLUGIN_TOOLS: readonly PluginTool[] = [
	{
		plugin: 'ppt-master',
		name: 'ppt_master_confirm',
		displayNameKey: 'plugins.pptMaster.confirmName',
		displayDescriptionKey: 'plugins.pptMaster.confirmDescription',
		Component: lazy(() => cards().then((module) => ({ default: module.ConfirmCard }))),
		takesNotes: true,
		historyRenderer: confirmHistory,
	},
	{
		plugin: 'ppt-master',
		name: 'ppt_master_preview',
		displayNameKey: 'plugins.pptMaster.previewName',
		displayDescriptionKey: 'plugins.pptMaster.previewDescription',
		Component: lazy(() => cards().then((module) => ({ default: module.PreviewCard }))),
		takesNotes: true,
		historyRenderer: previewHistory,
	},
];

const byName = new Map(PLUGIN_TOOLS.map((tool) => [tool.name, tool]));

export const pluginTool = (name: string): PluginTool | undefined => byName.get(name);
