/**
 * `ppt_master_confirm`: show the active confirmation stage as a card and
 * return the receipt once the user submits. One parked tool call drives every
 * card round (gallery pages, a rejected submit). Each round is a fresh card
 * on a new nonce, as it was in the original host: a card that outlived its
 * round would answer for a stale one.
 *
 * Leaving is “保存并稍后继续”: the typed fields are written into the project
 * before the call ends, so another session can offer them back. Only the
 * skill's successful submit writes a receipt; a draft never does.
 *
 * Ported from the PPT Master DSH plugin's `lib/confirm.js` (MIT). The model
 * never assembles a confirmation payload and never writes a receipt: the
 * skill's unchanged validation does, exactly as for the Confirm UI page.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';

import { PluginBridgeError, type PluginHost } from '../types';
import { droppedEdits, mergeDraft, stageInitial, type MergedDraft } from './confirmModel';
import type { Lang } from './i18n';
import type { ConfirmResult } from './results';
import type {
	CatalogPage,
	CardDetail,
	ConfirmFields,
	ConfirmModel,
	ConfirmView,
	Stage,
	Stage1Model,
	Stage2Model,
	StylePreview,
} from './types';

const MAX_ROUNDS = 80;
const CATALOG_LIMIT = 12;
/** The card protocol this loop speaks; a skill too old for it cannot be confirmed. */
const DESIGN_VERSION = 3;
/** How the receipt names the host that carried the confirmation. */
const HOST = 'super-agent';
const TOOL = 'ppt_master_confirm';

const VERSION_MISMATCH =
	'配套技能版本过旧，无法确认独立风格和必需配图。请同步更新技能和 ppt-master 插件。';
const BAD_PROJECT = 'project 是必填的：填项目目录，例如 projects/q4-review。';
const PAGE_FALLBACK =
	'这个项目暂时无法在对话里确认或预览。请按 SKILL.md 的页面分支处理：不要替用户做决定。';

type Words = Record<Lang, string>;

const pick = (table: Words, lang: string) => table[lang as Lang] || table.en;

const TITLES: Record<Stage, Words> = {
	1: {
		zh: '确认沟通契约与模板',
		'zh-TW': '確認溝通契約與範本',
		en: 'Confirm the communication contract and template choice',
		ja: 'コミュニケーション契約とテンプレートの確認',
	},
	2: {
		zh: '确认演示方案',
		'zh-TW': '確認簡報方案',
		en: 'Confirm the presentation plan',
		ja: 'プレゼンテーション案の確認',
	},
};

/** Where the user's decision leads, in the model's own terms. */
const RESUME: Record<Stage, string> = {
	1: `用户选择了稍后继续。用户回来说“继续”时，再次调用 ${TOOL}(project)；卡片会从当前阶段接着显示。`,
	2: `用户选择了稍后继续。用户回来说“继续”时，再次调用 ${TOOL}(project)；卡片会从当前阶段接着显示。`,
};
const RESUME_SAVED = (stage: Stage) =>
	`用户保存了草稿并选择稍后继续。用户回来说“继续”时，再次调用 ${TOOL}(project)；卡片会恢复草稿并停在第 ${stage} 阶段。`;

const STALE: Words = {
	zh: '这张卡片已过期，请在最新一张卡片上操作。',
	'zh-TW': '這張卡片已過期，請在最新一張卡片上操作。',
	en: 'This card is out of date. Use the most recent card.',
	ja: 'このカードは期限切れです。最新のカードで操作してください。',
};
const DROPPED: Words = {
	zh: '提交内容与卡片上填写的不一致，这次没有提交。请核对后在这张卡片上重新提交。',
	'zh-TW': '提交內容與卡片上填寫的不一致，這次沒有提交。請核對後在這張卡片上重新提交。',
	en: 'The submit did not match what is written on the card, so nothing was sent. Check the card and submit again.',
	ja: '送信内容がカードの入力と一致しないため、送信しませんでした。内容を確認してもう一度送信してください。',
};
const NOTICE: Record<'save_failed' | 'save_conflict', Words> = {
	save_failed: {
		zh: '草稿没有保存成功，填写的内容还在卡片上。可以重试，或选择不保存、稍后继续。',
		'zh-TW': '草稿沒有儲存成功，填寫的內容還在卡片上。可以重試，或選擇不儲存、稍後繼續。',
		en: 'The draft was not saved. What you typed is still on this card: try again, or continue later without saving.',
		ja: '下書きを保存できませんでした。入力内容はこのカードに残っています。もう一度試すか、保存せずに後で続けてください。',
	},
	save_conflict: {
		zh: '另一个会话也保存了这个项目的草稿。再点一次“保存并稍后继续”会改用这张卡片上的内容；想保留那边的草稿，请不要保存。',
		'zh-TW':
			'另一個工作階段也儲存了這個專案的草稿。再點一次「儲存並稍後繼續」會改用這張卡片上的內容；想保留那邊的草稿，請不要儲存。',
		en: 'Another session also saved a draft for this project. Choosing “Save and continue later” again keeps what is on this card; to keep the other draft, do not save.',
		ja: '別のセッションもこのプロジェクトの下書きを保存しました。もう一度「保存して後で続ける」を選ぶとこのカードの内容で上書きされます。相手の下書きを残すなら保存しないでください。',
	},
};

const noticeText = (kind: 'save_failed' | 'save_conflict', lang: string, fallback: string | null) =>
	pick(NOTICE[kind], lang) || fallback || null;

/** What a card's action leads to: another card, or the tool's result. */
type Decision = { again: true } | { result: ConfirmResult };

/** The template page that could not be loaded, offered again as a retry. */
interface CatalogRequest {
	kind: string;
	query: string;
	offset: number;
}

/** The template gallery's state between rounds. */
export interface ConfirmPanel extends CatalogPage {
	/** The template choice the gallery was opened from. */
	entry: ConfirmFields['template'];
	/** The control focus returns to when the gallery closes. */
	origin: string;
	retry?: CatalogRequest;
}

/** A draft saved by an earlier session, merged onto the current recommendation. */
export interface RestoredDraft extends MergedDraft {
	changedRecommendation: boolean;
}

/** What one round's card is drawn from. */
export interface ConfirmDetail extends CardDetail {
	view: 'confirm';
	session: { id: string; cwd: string };
	project: string;
	projectName: string;
	stage: Stage;
	model: ConfirmModel;
	revision: string;
	/** The typed fields: the recommendation's defaults plus the user's edits. */
	draft: ConfirmFields;
	panel: ConfirmPanel | null;
	error: string | null;
	errorKind: string | null;
	restored: RestoredDraft | null;
	projectionOk: boolean;
	projectionError: string | null;
}

/** What the card sends back when the user acts on it. */
export type ConfirmReply =
	| { action: 'replan' | 'reselect_template'; draft?: ConfirmFields }
	| { action: 'later'; draft?: ConfirmFields }
	| { action: 'note'; text: string }
	| { action: 'save'; draft?: ConfirmFields }
	| { action: 'back'; draft?: ConfirmFields; restore?: boolean }
	| { action: 'featured'; draft?: ConfirmFields }
	| {
			action: 'catalog';
			draft?: ConfirmFields;
			kind?: string;
			query?: string;
			offset?: number;
			origin?: string;
	  }
	| { action: 'submit'; draft?: ConfirmFields; selection?: Record<string, unknown> };

type WithoutDraft<T> = T extends unknown ? Omit<T, 'draft'> : never;

/** A card action before the card attaches what the user has typed. */
export type ConfirmAction = WithoutDraft<ConfirmReply>;

export type ConfirmPhase = 'loading' | 'ready' | 'done';

interface BridgeFailure {
	code: string;
	message: string;
	status: number;
	/** A deliberate refusal the user can fix on the card. */
	refused: boolean;
	details: unknown;
}

interface SubmitReceipt {
	result: Record<string, unknown>;
	template_selection: Record<string, unknown> | null;
	confirmation: Record<string, unknown>;
	next: string;
}

interface Loop {
	view: ConfirmView;
	stage: Stage;
	lang: string;
	panel: ConfirmPanel | null;
	draft: ConfirmFields;
	notice: string | null;
	noticeKind: string | null;
	focus: string | null;
	restored: RestoredDraft | null;
	savedVersion: number | null;
	rounds: number;
}

const asRecord = (value: unknown): Record<string, unknown> | undefined =>
	value && typeof value === 'object' ? (value as Record<string, unknown>) : undefined;

/** Project-scoped receipt of one card round; the skill requires this prefix. */
export const receiptId = (sessionId: string, callId: string, nonce: string) =>
	`dsh-answer/${sessionId}/${callId}/${nonce}`;

/** The title of the active stage's card. */
export const confirmTitle = (stage: Stage, lang: string) => pick(TITLES[stage] || TITLES[2], lang);

/** Kind of a server-owned candidate key: `library:<kind>:<id>`, `library:local:<kind>:<id>`, `explicit:<digest>:<kind>`. */
export function kindOfKey(key: string) {
	const parts = String(key).split(':');
	if (parts[0] === 'library') return parts.length === 4 ? parts[2] : parts[1];
	return parts.at(-1) || '';
}

// Only catalog artwork may be shown. Older recommendations name the base
// in the behavior text, sometimes directly next to Chinese characters.
export function directionStyle(
	model: Stage2Model,
	index: number,
	override?: string,
): StylePreview | undefined {
	const entries = model.visual_styles || [];
	const direction = model.directions.candidates[index];
	const lookup = (id: string | undefined) => entries.find((item) => item.id === id && item.cover);
	const explicit = lookup(override) || lookup(direction?.base_visual_style);
	if (explicit) return explicit;
	const behavior = direction?.visual_style_behavior || '';
	for (const token of behavior.toLowerCase().match(/[a-z0-9_-]+/g) || []) {
		const entry = lookup(token);
		if (entry) return entry;
	}
	const matches = entries.filter(
		(item) => item.cover && item.label && behavior.includes(item.label),
	);
	return matches.length === 1 ? matches[0] : undefined;
}

function bridgeFailure(error: unknown): BridgeFailure {
	const source = asRecord(error) ?? {};
	const code = typeof source.code === 'string' && source.code ? source.code : 'error';
	const message =
		typeof source.message === 'string' && source.message
			? String(source.message)
			: String(error);
	return {
		code,
		message,
		status: typeof source.status === 'number' ? source.status : 500,
		refused: code === 'rejected' || code === 'selection',
		details: source.details ?? null,
	};
}

/** The result of a call that failed, with the page as the way out when the cause is environmental. */
export function failure(error: unknown): ConfirmResult {
	const { code, message } = bridgeFailure(error);
	const environmental = [
		'skill_not_found',
		'python_not_found',
		'python_missing_deps',
		'python_failed',
		'bad_project',
		'project_outside_workspace',
		'NO_PROVIDER',
	].includes(code);
	return {
		status: 'error',
		error: { code, message },
		fallback: environmental ? 'page' : null,
		note: environmental ? PAGE_FALLBACK : null,
	};
}

/**
 * The confirmation loop, without React: `open` deals the first card, and every
 * `send` answers one card's action with the next card or with the result.
 */
export class ConfirmLoop {
	private readonly sessionId: string;
	private readonly callId: string;
	private readonly project: string | undefined;
	private readonly report: (update: {
		detail?: ConfirmDetail;
		phase?: ConfirmPhase;
		/** Why the call ended without a card, once its result is on its way. */
		notice?: string | null;
	}) => void;
	private host: PluginHost | null = null;
	private state: Loop | null = null;
	private nonce = '';
	private opened = false;
	private busy = false;
	private closed = false;
	/** A result whose round already ran, when delivering it failed. */
	private undelivered: ConfirmResult | null = null;

	constructor(
		sessionId: string,
		callId: string,
		project: string | undefined,
		report: (update: {
			detail?: ConfirmDetail;
			phase?: ConfirmPhase;
			notice?: string | null;
		}) => void,
	) {
		this.sessionId = sessionId;
		this.callId = callId;
		this.project = project;
		this.report = report;
	}

	/** The host of the latest render: its object is rebuilt while the parked call stays the same. */
	attach(host: PluginHost): void {
		this.host = host;
	}

	/** Read the active stage and deal its card; a project that cannot be read ends the call. */
	async open(): Promise<void> {
		if (this.opened) return;
		this.opened = true;
		if (typeof this.project !== 'string' || !this.project.trim()) {
			await this.finish(failure({ code: 'bad_project', message: BAD_PROJECT }));
			return;
		}
		try {
			const view = await this.view();
			const stage = view.stage;
			const initial = () => stageInitial(stage, view.model);
			const loop: Loop = {
				view,
				stage,
				lang: view.lang,
				panel: null,
				draft: {},
				notice: null,
				noticeKind: null,
				focus: null,
				restored: null,
				savedVersion: null,
				rounds: 0,
			};
			// A draft saved by an earlier session comes back on the first card. When
			// the recommendation changed since, only what the user edited is applied
			// and the moved fields are named for the user to check.
			const stored = view.draft?.draft;
			const saved = asRecord(stored);
			if (saved) {
				if (saved.stage !== stage) {
					// The stage moved on since this draft was saved: the receipt wins.
					await this.clearDraft();
				} else {
					loop.savedVersion =
						typeof view.draft?.version === 'number' &&
						Number.isInteger(view.draft.version)
							? view.draft.version
							: null;
					const merged = mergeDraft(
						{ fields: asRecord(saved.fields), baseline: asRecord(saved.baseline) },
						initial(),
						view.model,
					);
					loop.draft = merged.fields;
					if (merged.edited.length) {
						loop.restored = {
							...merged,
							changedRecommendation: saved.revision !== view.revision,
						};
						loop.focus = 'resume';
					}
				}
			}
			this.state = loop;
			this.deal();
		} catch (error) {
			await this.finish(failure(error));
		}
	}

	/** Answer one card's action with the next card or with the tool's result. */
	async send(reply: ConfirmReply | null): Promise<void> {
		const state = this.state;
		if (this.busy || this.closed || !state) return;
		this.busy = true;
		try {
			// A round that ran but could not deliver its result is not run again: a
			// repeated submit or save would reach the skill twice.
			let decision: Decision;
			if (this.undelivered) decision = { result: this.undelivered };
			else {
				try {
					decision = await this.decide(reply);
				} catch (error) {
					decision = { result: failure(error) };
				}
			}
			if ('result' in decision) await this.finish(decision.result);
			else if (state.rounds >= MAX_ROUNDS) {
				await this.finish({
					status: 'pending',
					stage: state.stage,
					resume: RESUME[state.stage],
					reason: 'too_many_rounds',
					draft_saved: false,
				});
			} else this.deal();
		} finally {
			this.busy = false;
		}
	}

	/** The next card: a new round on a new nonce, so no answer can act for an older one. */
	private deal(): void {
		const state = this.state;
		if (!state) return;
		state.rounds += 1;
		this.nonce = crypto.randomUUID();
		const detail: ConfirmDetail = {
			view: 'confirm',
			nonce: this.nonce,
			lang: state.lang,
			session: { id: this.sessionId, cwd: '' },
			project: this.project ?? '',
			projectName: state.view.project_name,
			stage: state.stage,
			model: state.view.model,
			revision: state.view.revision,
			draft: state.draft,
			panel: state.panel,
			error: state.notice,
			errorKind: state.noticeKind,
			focus: state.focus,
			restored: state.restored,
			projectionOk: state.view.projection_ok,
			projectionError: state.view.projection_error,
		};
		this.report({ detail, phase: 'ready' });
	}

	/** One pass of the original loop body: `again` is its `continue`, a result its `return`. */
	private async decide(reply: ConfirmReply | null): Promise<Decision> {
		const state = this.state;
		if (!state) return { result: { status: 'pending', draft_saved: false } };
		const pending = (extra: Partial<ConfirmResult> = {}): ConfirmResult => ({
			status: 'pending',
			stage: state.stage,
			resume: RESUME[state.stage],
			...extra,
		});
		// Every notice and focus is spent by the reply: the next card starts clean.
		state.notice = null;
		state.noticeKind = null;
		state.focus = null;
		// Leaving is "保存并稍后继续"; nobody answering or a closed card ends the call the same way.
		if (!reply || reply.action === 'later') return { result: pending({ draft_saved: false }) };
		// Free text typed instead of the card carries no page: it names no field, so it travels as a note.
		if (reply.action === 'note')
			return { result: pending({ user_note: reply.text, draft_saved: false }) };
		if (reply.draft && typeof reply.draft === 'object') state.draft = reply.draft;

		const { stage, lang } = state;
		const initial = () => stageInitial(stage, state.view.model);

		if (reply.action === 'featured' && stage === 1) {
			// A saved draft or a full-catalog pick can contain keys outside the initial five.
			try {
				const page = (await this.invoke('catalog.covers', {
					project: this.project,
					lang,
					kind: 'featured',
					selected_keys: state.draft.template?.selection_keys || [],
				})) as Partial<CatalogPage>;
				const model = state.view.model as Stage1Model;
				const template = { ...model.template, featured: page.items || [] };
				state.view = { ...state.view, model: { ...model, template } };
				state.focus = `quick-open:${page.items?.[0]?.key || ''}`;
			} catch (error) {
				state.notice = bridgeFailure(error).message;
				state.noticeKind = 'catalog_failed';
				state.focus = 'error';
			}
			return { again: true };
		}

		if (reply.action === 'catalog') {
			const request = {
				kind: String(reply.kind || 'all'),
				query: String(reply.query || ''),
				offset: Math.max(0, Number(reply.offset) || 0),
				limit: CATALOG_LIMIT,
			};
			const entry = state.panel?.entry ?? state.draft.template ?? initial().template;
			const origin =
				state.panel?.origin ||
				(typeof reply.origin === 'string' && reply.origin) ||
				`template:${request.kind}`;
			try {
				const page = (await this.invoke('catalog.covers', {
					project: this.project,
					lang,
					...request,
				})) as CatalogPage;
				state.panel = { ...page, entry, origin };
				state.focus = 'catalog';
			} catch (error) {
				state.panel = {
					...(state.panel || { ...request, total: 0, items: [] }),
					entry,
					origin,
					retry: request,
				};
				state.notice = bridgeFailure(error).message;
				state.noticeKind = 'catalog_failed';
				state.focus = 'error';
			}
			return { again: true };
		}

		if (reply.action === 'back') {
			if (reply.restore && state.panel?.entry)
				state.draft = { ...state.draft, template: state.panel.entry };
			// Coming back from the gallery lands on the template row the user left.
			state.focus = state.panel?.origin || 'template:all';
			if (
				!reply.restore &&
				(state.focus.startsWith('quick:') || state.focus.startsWith('basis:'))
			) {
				state.focus = 'template:edit';
			}
			state.panel = null;
			return { again: true };
		}

		if (reply.action === 'reselect_template' || reply.action === 'replan') {
			const action = reply.action;
			try {
				if (action === 'replan') {
					const saved = await this.saveDraft({
						stage,
						revision: state.view.revision,
						fields: state.draft,
						baseline: initial(),
					});
					if (!saved.ok) throw new Error(saved.message);
				}
				await this.invoke('confirm.change', {
					project: this.project,
					action,
					revision: state.view.revision,
					design_version: 4,
					template_plan_v1: true,
					page_count: state.draft.page_count,
					delivery_purpose: state.draft.delivery_purpose,
					direction_id: state.draft.direction_id,
					proactive_speaker_notes: state.draft.proactive_speaker_notes,
					proactive_custom_animations: state.draft.proactive_custom_animations,
					proactive_narration_audio: state.draft.proactive_narration_audio,
					generation_mode: state.draft.generation_mode,
				});
				return {
					result: pending({
						reason: action,
						draft_saved: action === 'replan',
						resume:
							action === 'replan'
								? '读取 confirm_ui/replan.json，按最新 request_id、页数和阅读模式重写第二阶段推荐，立即再调用 ppt_master_confirm。'
								: '立即调用 ppt_master_confirm 重新选择模板。',
					}),
				};
			} catch (error) {
				state.notice = bridgeFailure(error).message;
				state.focus = 'error';
				return { again: true };
			}
		}
		if (reply.action === 'save') {
			const outcome = await this.saveDraft({
				stage,
				revision: state.view.revision,
				fields: state.draft,
				baseline: initial(),
			});
			if (outcome.ok)
				return { result: pending({ draft_saved: true, resume: RESUME_SAVED(stage) }) };
			state.notice = noticeText(
				outcome.conflict ? 'save_conflict' : 'save_failed',
				lang,
				outcome.message,
			);
			state.noticeKind = outcome.conflict ? 'save_conflict' : 'save_failed';
			state.focus = 'error';
			return { again: true };
		}

		if (reply.action === 'submit') {
			// Re-read the draft at the door: a submit that dropped what the card
			// shows as edited never reaches the skill.
			const selection =
				reply.selection && typeof reply.selection === 'object' ? reply.selection : {};
			const lost = droppedEdits(selection, state.draft, state.view.model, stage);
			if (lost.length) {
				state.notice = pick(DROPPED, lang);
				state.noticeKind = 'dropped';
				state.focus = 'error';
				return { again: true };
			}
			try {
				const out = (await this.invoke('confirm.submit', {
					project: this.project,
					stage,
					revision: state.view.revision,
					...('design_version' in state.view.model && state.view.model.design_version
						? { design_version: state.view.model.design_version }
						: {}),
					template_plan_v1: state.view.model.template_plan_v1,
					selection,
					via: 'host',
					evidence: {
						receipt: receiptId(this.sessionId, this.callId, this.nonce),
						host: HOST,
						surface: `card:confirm:stage${stage}`,
					},
				})) as SubmitReceipt;
				// The skill closed the confirm draft with the receipt.
				state.savedVersion = null;
				return {
					result: {
						status: 'confirmed',
						stage,
						via: 'host',
						result: out.result,
						template_selection: out.template_selection,
						confirmation: out.confirmation,
						next: out.next,
					},
				};
			} catch (error) {
				const refused = bridgeFailure(error);
				if (refused.code === 'stale_view') {
					const previous = initial();
					state.view = await this.view();
					if (state.view.stage !== stage) throw error;
					state.panel = null;
					const merged = mergeDraft(
						{ fields: { ...state.draft }, baseline: { ...previous } },
						initial(),
						state.view.model,
					);
					state.draft = merged.fields;
					state.restored = merged.edited.length
						? { ...merged, changedRecommendation: true }
						: null;
					state.notice = pick(STALE, state.view.lang);
					state.focus = 'error';
					return { again: true };
				}
				if (!refused.refused) throw error;
				state.notice = refused.message; // the server's own words, shown on the card
				state.noticeKind = 'rejected';
				state.focus = 'error';
				return { again: true };
			}
		}

		// Unknown action: deal the same card unchanged.
		return { again: true };
	}

	/** `confirm.view`, refusing a skill too old for the card protocol. */
	private async view(): Promise<ConfirmView> {
		const view = (await this.invoke('confirm.view', {
			project: this.project,
			design_version: 4,
			template_plan_v1: true,
		})) as ConfirmView;
		const design = (view.model as Stage2Model | undefined)?.design_version;
		if (
			(design === 4 && !view.model.template_plan_v1) ||
			(view.stage === 2 && design !== DESIGN_VERSION && design !== 4)
		) {
			throw new PluginBridgeError('version_mismatch', VERSION_MISMATCH);
		}
		return view;
	}

	private async saveDraft(draft: {
		stage: Stage;
		revision: string;
		fields: ConfirmFields;
		baseline: ConfirmFields;
	}) {
		const state = this.state;
		try {
			const out = (await this.invoke('draft.write', {
				project: this.project,
				kind: 'confirm',
				draft,
				base_version: state?.savedVersion ?? null,
				session: this.sessionId,
			})) as { version?: number };
			if (state) state.savedVersion = typeof out.version === 'number' ? out.version : null;
			return { ok: true as const, conflict: false as const, message: null };
		} catch (error) {
			const refused = bridgeFailure(error);
			if (refused.code === 'draft_conflict' && state) {
				// The next save replaces the other session's draft, but only after the
				// user has been told and saves again.
				const current = asRecord(asRecord(refused.details)?.current);
				state.savedVersion =
					typeof current?.version === 'number' && Number.isInteger(current.version)
						? current.version
						: null;
				return { ok: false as const, conflict: true as const, message: refused.message };
			}
			return { ok: false as const, conflict: false as const, message: refused.message };
		}
	}

	private async clearDraft(): Promise<void> {
		try {
			await this.invoke('draft.clear', { project: this.project, kind: 'confirm' });
		} catch {
			// A draft left behind is ignored on the next view; it must not block the card.
		}
	}

	/** Hand a result to the reply. It rejects when the reply could not take it; the result then waits here. */
	private async finish(result: ConfirmResult): Promise<void> {
		const host = this.host;
		if (!host) throw new Error('The confirmation loop has no host.');
		this.undelivered = result;
		await host.submit(result);
		this.closed = true;
		this.report({
			phase: 'done',
			notice: result.status === 'error' ? (result.error?.message ?? null) : null,
		});
	}

	private invoke(cmd: string, args: Record<string, unknown>): Promise<unknown> {
		const host = this.host;
		if (!host) throw new Error('The confirmation loop has no host.');
		return host.bridge.invoke(cmd, args);
	}
}

/** The confirmation loop as card state: `detail` is the card on screen, `send` answers it. */
export function useConfirmLoop(host: PluginHost, project: string | undefined) {
	const [detail, setDetail] = useState<ConfirmDetail | null>(null);
	const [phase, setPhase] = useState<ConfirmPhase>('loading');
	const [openFailure, setOpenFailure] = useState<string | null>(null);
	// Undefined until the call ended; then the reason it ended without a card, or null.
	const [settled, setSettled] = useState<string | null>();
	// The host object is rebuilt on every render of the conversation, so the loop
	// is keyed by the parked call it answers, and takes the latest host as it comes.
	const loop = useMemo(
		() =>
			new ConfirmLoop(host.session.sessionId, host.toolCall.id, project, (update) => {
				if (update.detail) setDetail(update.detail);
				if (update.phase) setPhase(update.phase);
				if (update.phase === 'done') setSettled(update.notice ?? null);
			}),
		[host.session.sessionId, host.toolCall.id, project],
	);
	useEffect(() => {
		loop.attach(host);
	}, [loop, host]);
	useEffect(() => {
		loop.open().catch((error: unknown) => {
			setOpenFailure(error instanceof Error && error.message ? error.message : String(error));
		});
	}, [loop]);
	const send = useCallback((reply: ConfirmReply) => loop.send(reply), [loop]);
	return { detail, phase, send, openFailure, settled };
}
