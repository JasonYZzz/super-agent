import type { ContentBlock, ToolCallBlock } from '@agentscope-ai/agentscope/message';
import type { ComponentType } from 'react';

import { AskUserCard } from '@/components/chat/AskUserCard';
import { AskUserRenderer } from '@/components/chat/tool-renderers/AskUserRenderer';
import type { ToolRenderer } from '@/components/chat/tool-renderers/types';
import { ASK_USER_TOOL_NAME, parseAskUserPayload, toAskUserComposerResult } from '@/lib/ask-user';
import { passToCard } from '@/plugins/notes';
import { PluginPendingCard } from '@/plugins/PluginPendingCard';
import { pluginTool } from '@/plugins/registry';
import type { PluginSession } from '@/plugins/types';

export type ClientExternalToolResult =
	| string
	| number
	| boolean
	| null
	| ClientExternalToolResult[]
	| { [key: string]: ClientExternalToolResult };

export type PendingClientExternalToolProps = {
	toolCall: ToolCallBlock;
	onSubmit: (result: ClientExternalToolResult) => Promise<void>;
	onCancel?: () => void;
	cancelling: boolean;
	/** The conversation and reply the parked call belongs to; plugin cards scope every bridge call with it. */
	session?: PluginSession;
};

/** What `composerResult` returns when the text turned out not to be the tool's to answer. */
export const COMPOSER_AS_MESSAGE = Symbol('composer message');

export type ClientExternalToolRegistration = {
	name: string;
	displayNameKey: string;
	displayDescriptionKey: string;
	PendingComponent: ComponentType<PendingClientExternalToolProps>;
	canCompose?: (toolCall: ToolCallBlock) => boolean;
	/** `null` keeps the composer's content from going anywhere at all. */
	composerResult?: (
		blocks: ContentBlock[],
		toolCall: ToolCallBlock,
	) => ClientExternalToolResult | typeof COMPOSER_AS_MESSAGE | null;
	historyRenderer?: ToolRenderer;
};

export const CLIENT_EXTERNAL_TOOL_REGISTRY: readonly ClientExternalToolRegistration[] = [
	{
		name: ASK_USER_TOOL_NAME,
		displayNameKey: 'clientTools.askUser.name',
		displayDescriptionKey: 'clientTools.askUser.description',
		PendingComponent: AskUserCard,
		canCompose: (toolCall) => parseAskUserPayload(toolCall.input)?.questions.length === 1,
		composerResult: (blocks, toolCall) => toAskUserComposerResult(blocks, toolCall.input),
		historyRenderer: AskUserRenderer,
	},
];

const registrationsByName = new Map(
	CLIENT_EXTERNAL_TOOL_REGISTRY.map((registration) => [registration.name, registration]),
);

const pluginRegistrations = new Map<string, ClientExternalToolRegistration>();

export function getClientExternalToolRegistration(
	toolName: string,
): ClientExternalToolRegistration | undefined {
	const own = registrationsByName.get(toolName);
	if (own) return own;
	// A plugin's card is registered by its tool name, the same way AskUser is.
	const tool = pluginTool(toolName);
	if (!tool) return undefined;
	let registration = pluginRegistrations.get(toolName);
	if (!registration) {
		registration = {
			name: tool.name,
			displayNameKey: tool.displayNameKey,
			displayDescriptionKey: tool.displayDescriptionKey,
			PendingComponent: PluginPendingCard,
			// While the card waits, the composer is the user's way to answer it in their own words.
			canCompose: () => tool.takesNotes === true,
			composerResult: (blocks, toolCall) =>
				passToCard(blocks, toolCall.id) ? null : COMPOSER_AS_MESSAGE,
			historyRenderer: tool.historyRenderer,
		};
		pluginRegistrations.set(toolName, registration);
	}
	return registration;
}
