import { client, getBaseUrl, getUserId } from './client';
import type { ChatRequest } from './types';
import {
	getEnabledClientBuiltinTools,
	getEnabledClientExternalToolDefinitions,
} from '@/lib/client-external-tool-store';

export function assistantClientTools(
	agent: string,
	session: string,
): Pick<ChatRequest, 'client_builtin_tools' | 'client_external_tools'> {
	return {
		client_builtin_tools: getEnabledClientBuiltinTools(agent, session),
		client_external_tools: getEnabledClientExternalToolDefinitions(agent, session),
	};
}

export const assistantScope = () => [getBaseUrl(), getUserId()];
// Allow the assignment syntax shown by the executor to be pasted into the chat.
export function credentialValue(text: string, name: string): string | undefined {
	const assignment = /^(?:export\s+)?([A-Z_][A-Z0-9_]*)\s*[:=：]\s*(.*)$/i.exec(text.trim());
	if (assignment?.[1].toUpperCase() === name)
		return assignment[2].replace(/^(['"])(.*)\1$/, '$2');
	if (/^sk-[a-z0-9_-]*$/i.test(text.trim())) return text.trim();
}

export function containsCredential(text: string): boolean {
	return /SILICONFLOW_API_KEY\s*[:=：]\s*\S|\bsk-[a-z0-9_-]{12,}/i.test(text);
}

export interface Run {
	created: number;
	updated: number;
	attachments: string[];
	dialogue: { role: 'user' | 'assistant'; text: string }[];
	message_ids: string[];
	id: string;
	agent_id: string;
	session_id: string;
	goal: string;
	state: string;
	version: number;
	detail: string;
	reason?: string;
	credential_input?: { name: string; label: string } | null;
	presentation_available?: boolean;
	draft_available?: boolean;
	team?: {
		profile: string;
		filename: string;
		revision: number;
		source: string;
		count: number;
		members: {
			role: string;
			name: string;
			avatar_id: string;
			agent_id: string;
			session_id: string;
			state: string;
			detail?: string;
			attempt: number;
			tokens?: number;
			reservation?: number;
		}[];
	};
	plan?: { source: string; quote: string }[];
	skill_versions?: Record<string, string>;
	round: number;
	/** Weighted tokens spent so far: cache reads are discounted. */
	tokens: number;
	usage?: {
		model_calls: number;
		tool_calls: number;
		input_tokens: number;
		cache_input_tokens: number;
		output_tokens: number;
	};
	limits?: { rounds: number | null; tokens: number | null };
	progress?: { rows?: number; phase?: string; embedded?: number; total?: number };
	result?: {
		conclusion: string;
		quality: string;
		kind?: 'answer' | 'workspace';
		/** `reply` when the conclusion is the reply's own closing text. */
		origin?: 'reply';
		checks?: { rule: number; finding: string; evidence_index: number }[];
		validation?: { interpretation?: string };
		coverage?: { n_analyzed?: number };
		evidence?: { source: string; quote: string }[];
		limitations?: string | { message: string }[];
		warnings?: string[];
		delivery?: string[];
	};
}

export const terminal = (state: string) => ['succeeded', 'failed', 'canceled'].includes(state);
export const runLabel = (
	run: Run,
	t: (key: string, options?: { defaultValue?: string }) => string,
) =>
	run.result?.quality === 'with_warnings'
		? t('run.quality.withWarnings')
		: run.result?.quality === 'partial'
			? t('run.quality.partial')
			: t(`run.state.${run.state}`, { defaultValue: run.state });

/** Share of the task budget a run has spent, or null for runs that predate limits. */
export const budgetShare = (run: Run) =>
	run.limits?.tokens ? Math.min(1, run.tokens / run.limits.tokens) : null;

export const runApi = {
	list: (session: string, before?: string) =>
		client.get<Run[]>('/runs', { session_id: session, ...(before ? { before } : {}) }),
	get: (id: string) => client.get<Run>('/runs/' + id),
	events: (id: string, after = 0) =>
		client.get<{ seq: number; state: string; detail: string; created: number }[]>(
			'/runs/' + id + '/events',
			{
				after: String(after),
			},
		),
	assistant: () => client.post<{ agent_id: string; session_id: string | null }>('/assistant'),
	message: (
		body: Pick<ChatRequest, 'client_builtin_tools' | 'client_external_tools'> & {
			session_id: string;
			request_id: string;
			text: string;
			reply_to?: string;
			team_profile?: 'ticket-review-v1';
			attachments: { asset: string; filename: string; model_media_type?: string }[];
		},
	) => client.post<Run>('/assistant/messages', body),
	upload: (file: File) => {
		const form = new FormData();
		form.append('file', file);
		return client.post<{ asset: string; filename: string }>('/run-inputs', form);
	},
	setCredential: (run: Run, value: string) =>
		client.post<Run>(
			'/runs/' + run.id + '/credential',
			{ version: run.version, value },
			undefined,
			{ silent: true },
		),
	control: (run: Run, action: string, requestId: string, text = '', consent = false) =>
		client.post<Run>('/runs/' + run.id + '/' + action, {
			version: run.version,
			request_id: requestId,
			text,
			remote_consent: consent,
		}),
	draft: (id: string, signal: AbortSignal) =>
		client.stream('/runs/' + id + '/draft', { silent: true, signal }),
	file: (id: string, path: string, signal: AbortSignal) =>
		client.stream('/runs/' + id + '/files', { params: { path }, silent: true, signal }),
	skillDocument: (id: string, name: string, signal: AbortSignal) =>
		client.stream('/runs/' + id + '/skills/' + encodeURIComponent(name), {
			silent: true,
			signal,
		}),
	attachment: (id: string, index: number, signal: AbortSignal, revision?: number) =>
		client.stream('/runs/' + id + '/attachments/' + index, {
			silent: true,
			signal,
			params: revision ? { revision: String(revision) } : undefined,
		}),
	async download(id: string, path?: string) {
		const response = await client.stream('/runs/' + id + (path ? '/files' : '/archive'), {
			params: path ? { path } : undefined,
			silent: true,
		});
		const url = URL.createObjectURL(await response.blob());
		const a = document.createElement('a');
		a.href = url;
		a.download = path?.split('/').pop() || 'report.zip';
		a.click();
		setTimeout(() => URL.revokeObjectURL(url), 30000);
	},
};
