import type { ToolCallBlock } from '@agentscope-ai/agentscope/message';

/** A command the skill refused or could not serve, in the skill's own words. */
export class PluginBridgeError extends Error {
	readonly code: string;
	readonly status: number;
	readonly details: unknown;

	constructor(code: string, message: string, status = 500, details: unknown = null) {
		super(message);
		this.name = 'PluginBridgeError';
		this.code = code;
		this.status = status;
		this.details = details;
	}
}

export type PluginOpenResult = { ok: true } | { ok: false; reason: string };

/** What a card may ask the service to do on its plugin's behalf. */
export interface PluginBridge {
	/** Run one skill command and return its data; rejects with PluginBridgeError. */
	invoke(cmd: string, args?: Record<string, unknown>): Promise<unknown>;
	/** Keep a timed interaction open: the user is still working on the card. */
	hold(): Promise<void>;
	/** Hand one exported file of the session workspace to the user. */
	openFile(path: string): Promise<PluginOpenResult>;
	readFile?(path: string, signal: AbortSignal): Promise<Response>;
}

export interface PluginSession {
	agentId: string;
	sessionId: string;
	replyId: string;
}

export interface PluginHost {
	plugin: string;
	session: PluginSession;
	/** The parked call this card answers. Its `input` is the validated tool arguments. */
	toolCall: ToolCallBlock;
	bridge: PluginBridge;
	/** Return the tool's result to the waiting reply. */
	submit(result: unknown): Promise<void>;
	/** Stop the reply instead of answering it. */
	cancel(): void;
	cancelling: boolean;
}

export interface PluginCardProps {
	host: PluginHost;
}
