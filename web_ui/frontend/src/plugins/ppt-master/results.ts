/**
 * What the two interactive ppt-master tools return to the model. The loop
 * that assembles them lives in the card; these types are what the history
 * row reads back from the stored tool result.
 */

import type { PageRequest, Purpose, Stage } from './types';

export interface PluginToolError {
	code: string;
	message: string;
}

export interface ConfirmResult {
	status: 'confirmed' | 'pending' | 'error';
	stage?: Stage;
	via?: string;
	/** The confirmed values, in the shape the page writes to `result.json`. */
	result?: Record<string, unknown>;
	template_selection?: Record<string, unknown> | null;
	confirmation?: Record<string, unknown>;
	next?: string;
	/** Tells the model, in its own terms, how to bring the card back. */
	resume?: string;
	draft_saved?: boolean;
	user_note?: string;
	reason?: string;
	error?: PluginToolError;
	/** `"page"` when the model must follow the skill's browser-page branch instead. */
	fallback?: string | null;
	note?: string | null;
}

export interface PreviewResult {
	decision: 'approve' | 'revise' | 'none';
	purpose: Purpose;
	export_allowed: boolean;
	status: 'reviewed' | 'skipped' | 'paused' | 'incomplete' | 'closed' | 'empty';
	reason?: string;
	continue?: boolean;
	review?: string;
	draft_saved?: boolean;
	requests?: PageRequest[];
	resume?: { page: number; pending_requests: number };
	scope?: 'all' | 'selected';
	covers_deck?: boolean;
	reviewed_pages?: number[];
	next?: string;
	revision?: string;
	shown?: number;
	total?: number;
	failed?: { index?: number; file?: string; error: string }[];
	batch?: { from: number; to: number; of: number };
	delivered?: { path: string; openable: string | null } | null;
	note?: string;
}

/** The server-side export tool's result: the skill's publication receipt. */
export interface PublishResult {
	path: string;
	report?: string;
	status?: string;
	warnings?: string[];
}

/** Read the JSON a card returned, or null when the result is not one of ours. */
export function parseResult<T>(output: unknown): T | null {
	const text = Array.isArray(output)
		? output
				.filter((block) => block && typeof block === 'object' && 'text' in block)
				.map((block) => (block as { text: string }).text)
				.join('\n')
		: typeof output === 'string'
			? output
			: '';
	if (!text.trim()) return null;
	try {
		return JSON.parse(text) as T;
	} catch {
		return null;
	}
}
