import { client, getBaseUrl, getUserId } from './client';
import type { ChatRequest } from './types';
import {
	getEnabledClientBuiltinTools,
	getEnabledClientExternalToolDefinitions,
} from '@/lib/client-external-tool-store';

export type PptChoice = 'auto' | { template_keys: [] | [string]; visual_style: string | null };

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
	phase?: string;
	collaboration?: {
		required: number;
		responded: number;
		accepted: number;
		member_tokens: number | null;
		member_usage?: {
			reserved: number;
			settled: number;
			unknown: number;
			tokens: number;
			cost: number | null;
		} | null;
		member_call_limit?: number;
		root_usage?: {
			leader_tokens: number | null;
			total_tokens: number | null;
			cost: number | null;
		};
		root_deadline?: number | null;
		followups?: { id: string; step: string; cause: string }[];
		phase: string;
		review_id?: string;
		conflicts?: Record<string, { step: string; name: string; value: string; digest: string }[]>;
		resolution?: { reason: string; actor: string };
		steps: {
			id: string;
			name: string;
			intent: string;
			goal: string;
			agent_id: string;
			session_id?: string;
			run_id?: string;
			reason?: string;
			state: string;
			deadline: number;
			deadline_kind?: string;
			last_reminder?: number;
			overdue?: boolean;
			approval_pending?: boolean;
			reconciled?: boolean;
			acceptance?: string;
			model?: string;
			model_source?: string;
			project?: string;
			grant?: string;
			runtime?: string;
			stage?: string;
			paths?: string[];
			acceptance_hash?: string;
			access?: string;
			queued_at?: number;
			started_at?: number;
			finished_at?: number;
			tokens?: number;
			effort?: string;
			depends_on?: string[];
			artifacts?: string[];
			label?: string;
			attempt: number;
			digest?: string;
		}[];
	};
	editable?: boolean;
	edit_source?: { session_id: string; run_id?: string; message_id: string };
	created: number;
	updated: number;
	attachments: string[];
	dialogue: { role: 'user' | 'assistant'; text: string }[];
	message_ids: string[];
	supplements_received?: number;
	supplements_sent?: number;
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
	revision_available?: boolean;
	schedule_draft?: {
		goal: string;
		frequency: 'daily' | 'weekly';
		time: string;
		weekday?: number | null;
	} | null;
	revision_of?: string;
	draft_available?: boolean;
	source_event?: {
		id: string;
		thread: string;
		external_id: string;
		policy_version: number;
		actor: string;
	} | null;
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
			/** Tokens charged on behalf of a call that returned no usage, at its reservation. */
			estimated?: number;
			reservation?: number;
			operation?: string;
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
	/** `capped` runs pause on the limits above; `autonomous` ones run until delivered. */
	policy?: 'autonomous' | 'capped';
	/** The window the run's latest model request was sent in: numbers only, never text. */
	context?: RunContext | null;
	progress?: { rows?: number; phase?: string; embedded?: number; total?: number };
	result?: {
		conclusion: string;
		quality: string;
		kind?: 'answer' | 'workspace';
		/** `reply` when the conclusion is the reply's own closing text; `assembled` when it was
		 * written over several rounds and only the whole is the answer. */
		origin?: 'reply' | 'assembled';
		checks?: { rule: number; finding: string; evidence_index: number }[];
		validation?: { interpretation?: string };
		coverage?: { n_analyzed?: number };
		evidence?: { source: string; quote: string }[];
		limitations?: string | { message: string }[];
		warnings?: string[];
		delivery?: string[];
	};
}

export interface RunContext {
	policy_version: number;
	method: string;
	route: { key: string; window: number; output: number; margin: number; cap: number };
	factor: number;
	zones: Record<'Z0' | 'Z1' | 'Z2' | 'Z3' | 'Z4' | 'Z5' | 'Z6', number>;
	input_tokens: number;
	ratio: number;
	/** How many summaries the session is relying on, and how much of the record they cover. */
	generation: number;
	covered: number;
	trimmed: number;
	/** 1 and 2 are the levels at which the prompt's optional parts were left out. */
	level: number;
	retry: boolean;
	at: number;
	spent?: { summary_calls: number; summary_input_tokens: number; summary_output_tokens: number };
}

export const terminal = (state: string) => ['succeeded', 'failed', 'canceled'].includes(state);
type Translate = (key: string, options?: { defaultValue?: string }) => string;
export const runLabel = (run: Run, t: Translate) =>
	run.result?.quality === 'with_warnings'
		? t('run.quality.withWarnings')
		: run.result?.quality === 'partial'
			? t('run.quality.partial')
			: t(`run.state.${run.state}`, { defaultValue: run.state });

const waitingReasons = [
	'approval',
	'budget',
	'consent',
	'credential',
	'domain',
	'file',
	'input',
	'model',
	'outline',
	'stalled',
	'source_policy',
	'team_approval',
	'team_retry',
];
const reportPhases = ['prepare', 'engine', 'publication', 'published'];

/** The user already granted remote processing; the run only waits for its job to notice. */
export const consentRecorded = (run: Run) =>
	run.state === 'waiting_user' && run.reason === 'consent' && run.detail === '已记录本次远程授权';

/** The run cannot progress until the user decides something. */
export const needsAttention = (run: Run) =>
	(run.state === 'waiting_user' && !consentRecorded(run)) ||
	run.state === 'waiting_reconciliation';

/** Why a run is paused, or what it is doing, in the user's words. */
export const runHeading = (run: Run, t: Translate) => {
	if (
		run.collaboration &&
		!terminal(run.state) &&
		['running', 'waiting_user', 'queued'].includes(run.state)
	)
		return (
			t('delegation.' + run.collaboration.phase) +
			' · ' +
			run.collaboration.responded +
			'/' +
			run.collaboration.required +
			' ' +
			t('delegation.responses') +
			' · ' +
			run.collaboration.accepted +
			' ' +
			t('delegation.accepted')
		);
	if (consentRecorded(run)) return t('run.consentRecorded');
	if (run.state === 'waiting_user')
		return run.reason && waitingReasons.includes(run.reason)
			? t(`run.waiting.${run.reason}`)
			: runLabel(run, t);
	if (run.state === 'waiting_job')
		return run.progress?.phase && reportPhases.includes(run.progress.phase)
			? t(`run.phases.${run.progress.phase}`)
			: run.detail || runLabel(run, t);
	return runLabel(run, t);
};

/** Share of the task budget a run has spent, or null when the run has no budget to spend. */
export const budgetShare = (run: Run) =>
	run.limits?.tokens ? Math.min(1, run.tokens / run.limits.tokens) : null;

export const runApi = {
	list: (session: string, before?: string) =>
		client.get<Run[]>('/runs', { session_id: session, ...(before ? { before } : {}) }),
	/** The owner's unfinished runs in every session: what a reminder can point at. */
	open: (signal?: AbortSignal) =>
		client.get<Run[]>('/runs', { open: '1' }, { silent: true, signal }),
	get: (id: string) => client.get<Run>('/runs/' + id),
	events: (id: string, after = 0) =>
		client.get<{ seq: number; state: string; detail: string; created: number }[]>(
			'/runs/' + id + '/events',
			{
				after: String(after),
			},
		),
	assistant: () => client.post<{ agent_id: string; session_id: string | null }>('/assistant'),
	edit: (
		body: {
			agent_id: string;
			session_id: string;
			message_id: string;
			run_id?: string;
			text: string;
			request_id: string;
		} & Pick<ChatRequest, 'client_builtin_tools' | 'client_external_tools'>,
	) => client.post<Run>('/assistant/edits', body, undefined, { silent: true }),
	message: (
		body: Pick<ChatRequest, 'client_builtin_tools' | 'client_external_tools'> & {
			ppt_template?: PptChoice;
			session_id: string;
			request_id: string;
			text: string;
			reply_to?: string;
			preview_ref?: string;
			agent_id?: string;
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
