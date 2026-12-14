/**
 * `ppt_master_preview`: render pages as self-contained SVGs, show them in a
 * card, and return the user's verdict. One parked tool call drives every round
 * (the next batch, a refused answer, a result that did not reach the reply),
 * and every round is a fresh card, as it was where this loop ran on a host.
 *
 * One tool serves three previews, named by `purpose` so that the card and the
 * workflow agree on what is at stake:
 *
 *   stage      an early look while production runs; a budget ends the wait by
 *              itself and nobody answering means "carry on"
 *   final      the whole-deck review before export; it waits, nothing but an
 *              explicit approval of the complete deck sets `export_allowed`,
 *              and every other way out leaves the review pending
 *   delivered  the exported deck; feedback starts a new revision round, and
 *              ending the view exports nothing again
 *
 * A call that omits `purpose` is read from its arguments the way it always
 * was: `delivered` shows the deck, a budget paces a stage preview, anything
 * else is the final review.
 *
 * Ported from the PPT Master DSH plugin's `lib/preview.js` (MIT).
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { RefObject } from 'react';

import type { PluginHost } from '../types';
import type {
	Asset,
	CardDetail,
	DraftDocument,
	PageRequest,
	PreviewListing,
	Purpose,
	RenderedSlide,
	SlideListing,
	StylePreview,
} from './types';

const TOOL = 'ppt_master_preview';
const MAX_PAGES = 24;
// One card carries every page of a batch; keep it under a size the browser
// serves quickly. Pages beyond the budget keep their address, so nothing is
// unreachable.
const MAX_TOTAL_BYTES = 2_500_000;
// A card whose answers cannot be trusted gets that many fresh cards before
// the call gives up and leaves the review pending.
const MAX_REASKS = 3;
const MAX_DRAFT_REQUESTS = 50;
const TICK_MS = 250;
const BAD_PROJECT = 'project 是必填的：填项目目录，例如 projects/q4-review。';
const PAGE_FALLBACK =
	'这个项目暂时无法在对话里确认或预览。请按 SKILL.md 的页面分支处理：不要替用户做决定。';
const ENVIRONMENTAL = [
	'skill_not_found',
	'python_not_found',
	'python_missing_deps',
	'python_failed',
	'bad_project',
	'project_outside_workspace',
	'NO_PROVIDER',
];

type Words = Record<'zh' | 'zh-TW' | 'en' | 'ja', string>;

const TITLES: Record<Purpose, Words> = {
	stage: {
		zh: '预览演示页面',
		'zh-TW': '預覽簡報頁面',
		en: 'Preview the slides',
		ja: 'スライドのプレビュー',
	},
	final: {
		zh: '审阅整份演示稿',
		'zh-TW': '審閱整份簡報',
		en: 'Review the whole deck',
		ja: 'スライド全体を確認',
	},
	delivered: {
		zh: '成稿已导出',
		'zh-TW': '成稿已匯出',
		en: 'The deck is exported',
		ja: '完成稿を書き出しました',
	},
};

const REFUSALS: Record<string, string> = {
	bad_requests: '修改要求没有送到：格式不对。内容还在卡片上，请重试。',
	target_mismatch: '修改要求没有送到：目标页与文件名对不上。请核对每条修改的目标页后再提交。',
	page_outside_batch:
		'修改要求没有送到：有一条修改指向这张卡片以外的页。请改成当前批次里的页，或选“整份稿子”。',
	last_batch: '这已经是最后一批。请提交修改要求，或批准整稿。',
	unknown_action: '这张卡片没有识别刚才的操作，请再试一次。',
	stale: '刚才的操作来自一张旧卡片，请在这张卡片上重新操作。',
	save_failed: '草稿没有保存成功，内容还在卡片上。可以重试，或选择不保存、稍后继续。',
	save_conflict:
		'另一个会话也保存了这个项目的审阅草稿。再点一次“保存并稍后继续”会改用这张卡片上的内容；想保留那边的草稿，请不要保存。',
};

export const PURPOSES = ['stage', 'final', 'delivered'] as const;

/** The call's arguments. Export is the publish tool's own step, so there is no `publish` here. */
export interface PreviewArgs {
	project: string;
	purpose?: string;
	pages?: string;
	budget_s?: number;
	delivered?: string;
}

/** A page the card could not show, with the skill's reason. */
export interface FailedPage {
	index?: number;
	file?: string;
	error?: string | null;
}

interface PageDiff {
	changed: number[];
	removed: number[];
	flagged: number;
}

interface PageSignature {
	index: number;
	file: string | null;
	mtime: number | null;
}

/** What `preview.slides` serves: the skill names the project as it resolved it, and the
 *  bridge adds the workspace root that openable addresses are relative to. */
type Listing = PreviewListing & { project?: string; workspace?: string; workspace_alias?: string };

/** What one round's card is drawn from. */
export interface PreviewDetail extends Omit<CardDetail, 'stage'> {
	view: 'preview';
	/** The question the card answers, as the original host put it. */
	title: string;
	session: { id: string; cwd: string };
	/** The project as the skill resolved it. */
	project: string;
	projectName: string;
	preview: {
		pagePlan: PreviewListing['page_plan'];
		confirmedStyle: (StylePreview & { desc: string }) | null;
		assets: Asset[];
		purpose: Purpose;
		slides: RenderedSlide[];
		failed: FailedPage[];
		more: boolean;
		total: number;
		requested: string;
		batch: { from: number; to: number; of: number };
		signature: PageSignature[];
		budget_s: number;
		delivered: { path: string; openable: string | null } | null;
		draft: { page: number | null; requests: PageRequest[]; diff: PageDiff | null } | null;
		error: string | null;
		errorKind: string | null;
		errorDetail: string | null;
	};
}

/** What the card sends back for one round: its action, stamped with the round it was drawn for. */
export interface PreviewReply {
	nonce?: string;
	action: string;
	draft?: unknown;
	requests?: unknown;
	text?: unknown;
}

export type PreviewPhase = 'loading' | 'ready' | 'done';

export interface CarrierSnapshot {
	/** Live time left on a timed preview; absent once the wait has no deadline. */
	countdown?: { remainingMs: number; running: boolean };
	waitState: 'counting' | 'editing' | 'continued';
	closed: boolean;
}

/** The countdown, which the loop owns so that it keeps running while the card is hidden. */
export interface CardCarrier {
	snapshot: CarrierSnapshot;
	/** Freeze the countdown: the user started working on the card. */
	engage(): void;
	/** Drop the deadline: the user asked not to be continued automatically. */
	takeTime(): void;
}

/** How a failed call ends: with the page as the way out when the cause is environmental. */
export interface PreviewFailure {
	status: 'error';
	error: { code: string; message: string };
	fallback: 'page' | null;
	note: string | null;
}

export class ToolError extends Error {
	readonly code: string;

	constructor(code: string, message: string) {
		super(message);
		this.name = 'ToolError';
		this.code = code;
	}
}

const asRecord = (value: unknown): Record<string, unknown> | null =>
	value && typeof value === 'object' ? (value as Record<string, unknown>) : null;

function describe(error: unknown): { code: string; message: string; details: unknown } {
	const source = asRecord(error);
	const code = typeof source?.code === 'string' && source.code ? source.code : 'error';
	const message =
		typeof source?.message === 'string' && source.message ? source.message : String(error);
	return { code, message, details: source?.details ?? null };
}

/** The result a failed call returns, in the shape the original tool wrapper gave it. */
export function failure(error: unknown): PreviewFailure {
	const { code, message } = describe(error);
	const environmental = ENVIRONMENTAL.includes(code);
	return {
		status: 'error',
		error: { code, message },
		fallback: environmental ? 'page' : null,
		note: environmental ? PAGE_FALLBACK : null,
	};
}

/** The call's arguments as the loop reads them. */
export function readPreviewArgs(input: string): PreviewArgs {
	let raw: Record<string, unknown> | null = null;
	try {
		raw = asRecord(JSON.parse(input));
	} catch {
		// Unreadable arguments end the call as a missing project does.
	}
	const text = (value: unknown) => (typeof value === 'string' ? value : undefined);
	const budget = Number(raw?.budget_s);
	return {
		project: text(raw?.project) ?? '',
		purpose: text(raw?.purpose),
		pages: text(raw?.pages),
		budget_s: typeof raw?.budget_s === 'number' ? budget : undefined,
		delivered: text(raw?.delivered),
	};
}

/**
 * The preview a call asks for. An explicit `purpose` wins; otherwise the
 * arguments decide, exactly as the tool behaved before `purpose` existed.
 */
export function resolvePurpose(args: PreviewArgs): Purpose {
	const named = typeof args.purpose === 'string' ? args.purpose.trim() : '';
	if ((PURPOSES as readonly string[]).includes(named)) {
		if (named === 'delivered' && !deliveredOf(args)) {
			throw new ToolError(
				'bad_request',
				'purpose 是 delivered 时，必须用 delivered 指向已导出的 PPTX。',
			);
		}
		return named as Purpose;
	}
	if (named)
		throw new ToolError('bad_request', `purpose 必须是 ${PURPOSES.join('、')} 之一，或省略。`);
	if (deliveredOf(args)) return 'delivered';
	if (Number(args.budget_s) > 0) return 'stage';
	return 'final';
}

function deliveredOf(args: PreviewArgs): string | null {
	return typeof args.delivered === 'string' && args.delivered.trim()
		? args.delivered.trim()
		: null;
}

/** Parse "all" | "1-5" | "3,7" | "6" into sorted unique 1-based page numbers. */
export function parsePages(spec: unknown, total: number): number[] {
	const text = spec === undefined || spec === null ? '' : String(spec).trim();
	if (text === '' || text === 'all') return range(1, total);
	const out = new Set<number>();
	for (const part of text.split(/[\s,;]+/).filter(Boolean)) {
		const span = /^(\d+)\s*-\s*(\d+)$/.exec(part);
		if (span) {
			const [lo, hi] = [Number(span[1]), Number(span[2])].sort((a, b) => a - b);
			range(Math.max(1, lo), Math.min(total, hi)).forEach((index) => out.add(index));
			continue;
		}
		if (/^\d+$/.test(part)) out.add(Number(part));
	}
	return [...out].filter((index) => index >= 1 && index <= total).sort((a, b) => a - b);
}

function range(lo: number, hi: number): number[] {
	const out: number[] = [];
	for (let index = lo; index <= hi; index += 1) out.push(index);
	return out;
}

const isAbsolutePath = (value: string) => value.startsWith('/') || /^[A-Za-z]:[\\/]/.test(value);

/** `target` made absolute against `root`, textual as `path.resolve` is. */
function resolvePath(root: string, target: string): string {
	const absolute = isAbsolutePath(target) ? target : `${root}/${target}`;
	const drive = /^[A-Za-z]:/.exec(absolute)?.[0] ?? '';
	const parts: string[] = [];
	for (const part of absolute.slice(drive.length).split(/[\\/]+/)) {
		if (!part || part === '.') continue;
		if (part === '..') parts.pop();
		else parts.push(part);
	}
	return `${drive}/${parts.join('/')}`;
}

/** `to` written relative to `from`, or null when it lies outside `from`. */
function relativePath(from: string, to: string): string | null {
	return to === from ? '' : to.startsWith(`${from}/`) ? to.slice(from.length + 1) : null;
}

/** The deck as the skill named it: where it is, and the address a card opens it by. */
function deliveredTarget(
	root: string | null,
	delivered: string,
	alias?: string,
): { path: string; openable: string | null } {
	// Without the workspace root a relative deck is kept as written: the
	// bridge resolves it against the workspace, as it does for the project.
	if (root === null)
		return { path: delivered, openable: isAbsolutePath(delivered) ? null : delivered };
	const path = resolvePath(root, delivered);
	return {
		path,
		openable: relativePath(root, path) ?? (alias ? relativePath(alias, path) : null),
	};
}

/**
 * Turn what a card sent into the requests the workflow may act on, or name
 * why it cannot. A page target must be one this card showed and its file must
 * be the roster's file for that page; a whole-deck request carries no file.
 * The loop cannot see text a card never sent, so it never guesses a target.
 */
export function normalizeRequests(
	raw: unknown,
	{ batch, roster }: { batch: number[]; roster: Map<number, string | undefined> },
): { ok: true; requests: PageRequest[] } | { ok: false; reason: string } {
	if (raw === undefined || raw === null) return { ok: true, requests: [] };
	if (!Array.isArray(raw)) return { ok: false, reason: 'bad_requests' };
	const shown = new Set(batch);
	const requests: PageRequest[] = [];
	for (const item of raw) {
		const row = asRecord(item);
		if (!row || Array.isArray(item)) return { ok: false, reason: 'bad_requests' };
		const text = typeof row.text === 'string' ? row.text.trim() : '';
		if (!text) continue; // an empty line is not a request and never blocks an approval
		const file = typeof row.file === 'string' && row.file ? row.file : null;
		if (row.index === undefined || row.index === null) {
			if (file) return { ok: false, reason: 'target_mismatch' };
			requests.push({ index: null, file: null, text });
			continue;
		}
		const index = row.index;
		if (!Number.isInteger(index) || !shown.has(index as number)) {
			return { ok: false, reason: 'page_outside_batch' };
		}
		const expected = roster.get(index as number) ?? null;
		if (file && file !== expected) return { ok: false, reason: 'target_mismatch' };
		requests.push({ index: index as number, file: expected, text });
	}
	return { ok: true, requests };
}

/** Requests kept exactly as typed, for a draft: only the shape is made safe. */
function draftRequests(raw: unknown): PageRequest[] {
	if (!Array.isArray(raw)) return [];
	return raw.slice(0, MAX_DRAFT_REQUESTS).flatMap((item) => {
		const row = asRecord(item);
		if (!row || Array.isArray(item)) return [];
		return [
			{
				index: Number.isInteger(row.index) ? (row.index as number) : null,
				file: typeof row.file === 'string' ? row.file.slice(0, 255) : null,
				text: typeof row.text === 'string' ? row.text.slice(0, 20_000) : '',
			},
		];
	});
}

function pendingCount(requests: PageRequest[]): number {
	return requests.filter((item) => typeof item.text === 'string' && item.text.trim()).length;
}

/** A saved review draft applied to this call. */
export interface RestoredReview {
	version: number | null;
	/** Where the saved batch starts, as an offset into the requested pages. */
	start: number;
	page: number | null;
	requests: PageRequest[];
	diff: PageDiff | null;
	ignored?: 'other_pages';
}

/**
 * Apply a saved review draft to this call. The draft belongs to this call when
 * it was saved for the same purpose and the same pages; anything else is left
 * alone. Pages that changed since the draft was saved are reported so the card
 * can ask the user to check them before the requests are sent.
 */
export function restoreReview(
	stored: DraftDocument | null,
	{
		purpose,
		requested,
		slides,
	}: { purpose: Purpose; requested: number[]; slides: SlideListing[] },
): RestoredReview {
	const fresh: RestoredReview = {
		version: null,
		start: 0,
		page: requested[0] ?? null,
		requests: [],
		diff: null,
	};
	const draft = asRecord(stored?.draft);
	if (!draft) return fresh;
	if (draft.purpose !== purpose || !Array.isArray(draft.requested)) return fresh;
	if (
		draft.requested.length !== requested.length ||
		draft.requested.some((page, index) => page !== requested[index])
	) {
		return { ...fresh, ignored: 'other_pages' };
	}
	const roster = new Map(slides.map((slide, position) => [slide.index ?? position + 1, slide]));
	const changed: number[] = [];
	const removed: number[] = [];
	for (const entry of Array.isArray(draft.signature) ? draft.signature : []) {
		const savedPage = asRecord(entry);
		if (!savedPage) continue;
		const index = savedPage.index as number;
		const now = roster.get(index);
		if (!now) removed.push(index);
		else if (now.file !== savedPage.file || Number(now.mtime) !== Number(savedPage.mtime))
			changed.push(index);
	}
	const requests = draftRequests(draft.requests);
	const flagged = requests.filter(
		(item) =>
			item.index != null && (changed.includes(item.index) || removed.includes(item.index)),
	).length;
	const saved = Number.isInteger(draft.start) ? (draft.start as number) : 0;
	const start = Math.min(Math.max(0, saved), requested.length - 1);
	const page = requested.includes(draft.page as number)
		? (draft.page as number)
		: (requested[start] ?? null);
	return {
		version:
			typeof stored?.version === 'number' && Number.isInteger(stored.version)
				? stored.version
				: null,
		start,
		page,
		requests,
		diff: changed.length || removed.length ? { changed, removed, flagged } : null,
	};
}

const encoder = new TextEncoder();
const byteLength = (text: string) => encoder.encode(text).length;

const pick = <T>(pages: number[], byPage: Map<number, T>): T[] =>
	pages.flatMap((index) => {
		const item = byPage.get(index);
		return item ? [item] : [];
	});

/** Drop the keys a result leaves out on purpose, so the model never reads `"revision": undefined`. */
function compact(result: Record<string, unknown>): Record<string, unknown> {
	return Object.fromEntries(Object.entries(result).filter(([, value]) => value !== undefined));
}

const receipt = (sessionId: string, callId: string, nonce: string) =>
	`dsh-answer/${sessionId}/${callId}/${nonce}`;

const newNonce = () => crypto.randomUUID();

/** Short stable id for one preview's page set: the first 12 hex digits of its SHA-256. */
async function scopeHash(text: string): Promise<string> {
	const bytes = encoder.encode(text);
	const subtle = globalThis.crypto?.subtle;
	if (subtle) {
		const digest = new Uint8Array(await subtle.digest('SHA-256', bytes));
		return [...digest.slice(0, 6)].map((byte) => byte.toString(16).padStart(2, '0')).join('');
	}
	// Without SubtleCrypto (an insecure origin) two 24-bit FNV-1a sums still give 12 hex digits.
	const sum = (offset: number) => {
		let hash = 2166136261 ^ offset;
		for (const byte of bytes) hash = Math.imul(hash ^ byte, 16777619);
		return (hash & 0xffffff).toString(16).padStart(6, '0');
	};
	return `${sum(0)}${sum(bytes.length)}`;
}

const IDLE_SNAPSHOT: CarrierSnapshot = {
	countdown: undefined,
	waitState: 'counting',
	closed: false,
};

function sameSnapshot(a: CarrierSnapshot, b: CarrierSnapshot): boolean {
	if (a.waitState !== b.waitState || a.closed !== b.closed) return false;
	if (!a.countdown || !b.countdown) return a.countdown === b.countdown;
	return (
		a.countdown.remainingMs === b.countdown.remainingMs &&
		a.countdown.running === b.countdown.running
	);
}

function deferred<T>() {
	let resolve!: (value: T) => void;
	let reject!: (error: unknown) => void;
	const promise = new Promise<T>((res, rej) => {
		resolve = res;
		reject = rej;
	});
	return { promise, resolve, reject };
}

/** Thrown after the card is gone, so that a loop still in flight stops without a word. */
class Disposed extends Error {
	constructor() {
		super('The card was closed');
		this.name = 'Disposed';
	}
}

/** One card round: a wait for the card's answer, and a promise for the work that follows it. */
interface Round {
	nonce: string;
	answered: Promise<PreviewReply | null>;
	resolveAnswer: (reply: PreviewReply | null) => void;
	settled: Promise<void>;
	resolveSettled: () => void;
	rejectSettled: (error: unknown) => void;
	/** False once an answer or the deadline ended the wait. */
	open: boolean;
	deadline: number | null;
	remainingMs: number;
	running: boolean;
}

interface ReviewState {
	page: number | null;
	requests: PageRequest[];
	error: string | null;
	errorKind: string | null;
	note: string | null;
	focus: string | null;
	baseVersion: number | null;
}

interface SettleContext {
	purpose: Purpose;
	more: boolean;
	coversDeck: boolean;
	requested: number[];
	batch: number[];
	roster: Map<number, string | undefined>;
	failed: FailedPage[];
	state: ReviewState;
	nonce: string;
	save: () => Promise<
		{ ok: true; version: number | null } | { ok: false; conflict: boolean; message: string }
	>;
	approve: () => Promise<void>;
	consume: (every: boolean) => Promise<void>;
}

/** What happens after one answer: `reask` shows the same batch again; anything else ends the call or moves on. */
type Verdict =
	| { type: 'next' }
	| {
			type: 'reask';
			reason: string;
			note?: string | null;
			requests?: PageRequest[];
			page?: number;
	  }
	| {
			type: 'skipped' | 'paused' | 'incomplete' | 'closed' | 'revise' | 'approve';
			result: Record<string, unknown>;
	  };

/**
 * Read one answer into what happens next. `type` is `reask` when the card
 * must be shown again; anything else ends the call or moves to the next batch.
 */
async function settle(reply: PreviewReply | null, context: SettleContext): Promise<Verdict> {
	const { purpose, more, coversDeck, requested, batch, roster, failed, state } = context;
	// The card also offers repair actions for failed pages from earlier batches.
	const normalize = (raw: unknown) =>
		normalizeRequests(raw, {
			batch: [
				...batch,
				...failed.flatMap((page) => (page.index === undefined ? [] : [page.index])),
			],
			roster,
		});
	const base = { decision: 'none', purpose, export_allowed: false };
	const paused = (reason: string): Verdict => ({
		type: 'paused',
		result: {
			...base,
			status: 'paused',
			reason,
			continue: false,
			draft_saved: false,
			review: purpose === 'final' ? 'pending' : undefined,
		},
	});
	const revise = async (requests: PageRequest[]): Promise<Verdict> => {
		await context.consume(false);
		return {
			type: 'revise',
			result: {
				...base,
				status: 'reviewed',
				decision: 'revise',
				requests,
				continue: false,
				reason: 'requests',
				review: purpose === 'final' ? 'pending' : undefined,
				revision: purpose === 'delivered' ? 'new_round' : undefined,
			},
		};
	};

	// Nobody answered: a stage preview carries on; a review stays pending.
	if (!reply) {
		return purpose === 'stage'
			? {
					type: 'skipped',
					result: { ...base, status: 'skipped', reason: 'timeout', continue: true },
				}
			: {
					type: 'paused',
					result: {
						...base,
						status: 'paused',
						reason: 'timeout',
						continue: false,
						review: 'pending',
						draft_saved: false,
					},
				};
	}
	// Free text typed into the composer carries no nonce by nature; it names
	// no page, so it is a whole-deck request.
	if (reply.action === 'note' && reply.text) {
		await context.consume(false);
		return {
			type: 'revise',
			result: {
				...base,
				status: 'reviewed',
				decision: 'revise',
				reason: 'note',
				continue: false,
				requests: [{ index: null, file: null, text: String(reply.text) }],
			},
		};
	}
	// A closed card is reported as "later" without a nonce: nothing was
	// typed on it, so there is nothing a nonce could vouch for.
	if (reply.action === 'later') return paused('paused');
	if (reply.nonce !== context.nonce) return { type: 'reask', reason: 'stale' };

	if (reply.action === 'save') {
		const draft = asRecord(reply.draft) ?? {};
		const page = Number.isInteger(draft.page) ? (draft.page as number) : state.page;
		if (requested.includes(page as number)) state.page = page;
		if (Array.isArray(draft.requests)) state.requests = draftRequests(draft.requests);
		const saved = await context.save();
		if (saved.ok) {
			return {
				type: 'paused',
				result: {
					...base,
					status: 'paused',
					reason: 'paused',
					continue: false,
					draft_saved: true,
					review: purpose === 'final' ? 'pending' : undefined,
					resume: { page: state.page, pending_requests: pendingCount(state.requests) },
				},
			};
		}
		return {
			type: 'reask',
			reason: saved.conflict ? 'save_conflict' : 'save_failed',
			note: saved.message,
		};
	}
	switch (reply.action) {
		case 'close':
			return purpose === 'delivered'
				? {
						type: 'closed',
						result: {
							...base,
							status: 'closed',
							reason: 'ended',
							continue: false,
							next: 'none',
						},
					}
				: paused('paused');
		case 'skip':
			return purpose === 'stage'
				? {
						type: 'skipped',
						result: { ...base, status: 'skipped', reason: 'skipped', continue: true },
					}
				: paused('paused');
		case 'next':
			return more ? { type: 'next' } : { type: 'reask', reason: 'last_batch' };
		case 'approve': {
			const check = normalize(reply.requests);
			if (!check.ok) return { type: 'reask', reason: check.reason, requests: state.requests };
			// Pending requests are never approved away: an approve that carries
			// them is read as the revision the user was writing.
			if (check.requests.length) return revise(check.requests);
			if (more || failed.length) {
				return {
					type: 'incomplete',
					result: {
						...base,
						status: 'incomplete',
						reason: 'incomplete_preview',
						continue: false,
					},
				};
			}
			// A whole-deck approval in the final review closes every review draft:
			// nothing is left to review. Any other verdict consumes only its own.
			if (purpose === 'final' && coversDeck) {
				try {
					await context.approve();
				} catch (error) {
					return {
						type: 'incomplete',
						result: {
							...base,
							status: 'incomplete',
							reason: 'review',
							note: describe(error).message,
							continue: false,
						},
					};
				}
			}
			await context.consume(purpose === 'final' && coversDeck);
			return {
				type: 'approve',
				result: {
					decision: 'approve',
					purpose,
					status: 'reviewed',
					scope: coversDeck ? 'all' : 'selected',
					covers_deck: coversDeck,
					reviewed_pages: requested,
					// Only the final review of the complete deck, approved in so
					// many words, hands the workflow permission to export.
					export_allowed: purpose === 'final' && coversDeck,
					continue: purpose !== 'final',
					next: purpose === 'final' && coversDeck ? 'export' : 'continue',
				},
			};
		}
		case 'revise': {
			const check = normalize(reply.requests);
			if (!check.ok) return { type: 'reask', reason: check.reason, requests: state.requests };
			if (!check.requests.length) {
				// The card offers no empty revision; one that arrives anyway is no decision.
				return purpose === 'stage'
					? {
							type: 'skipped',
							result: {
								...base,
								status: 'skipped',
								reason: 'empty_revision',
								continue: true,
							},
						}
					: paused('empty_revision');
			}
			return revise(check.requests);
		}
		default:
			return { type: 'reask', reason: 'unknown_action' };
	}
}

interface LoopView {
	detail: (detail: PreviewDetail) => void;
	phase: (phase: PreviewPhase) => void;
	/** Why the call ended, once its result is on its way: null when it ended as intended. */
	settled: (notice: string | null) => void;
	snapshot: (update: (previous: CarrierSnapshot) => CarrierSnapshot) => void;
}

interface LoopController {
	start(): Promise<void>;
	/** Answer the round on screen, or pass null when nobody answered in time. */
	answer(reply: PreviewReply | null): Promise<void>;
	engage(): void;
	takeTime(): void;
	dispose(): void;
}

/**
 * The preview loop, without React: `start` deals the first card, and every
 * `answer` settles one card's action with the next card or the call's result.
 */
function createLoop(
	hostRef: RefObject<PluginHost>,
	args: PreviewArgs,
	view: LoopView,
): LoopController {
	let active = true;
	let current: Round | null = null;
	let timer: ReturnType<typeof setInterval> | null = null;

	const session = { id: hostRef.current.session.sessionId, cwd: '' };
	const callId = hostRef.current.toolCall.id;
	const invoke = (cmd: string, request: Record<string, unknown>) =>
		hostRef.current.bridge.invoke(cmd, request);
	const alive = () => {
		if (!active) throw new Disposed();
	};
	const stopTimer = () => {
		if (timer !== null) clearInterval(timer);
		timer = null;
	};
	const snapshotOf = (): CarrierSnapshot => {
		const round = current;
		if (!round || round.deadline === null) return IDLE_SNAPSHOT;
		return {
			countdown: { remainingMs: Math.round(round.remainingMs), running: round.running },
			waitState: round.running ? 'counting' : 'editing',
			closed: false,
		};
	};
	const publishSnapshot = () => {
		const next = snapshotOf();
		view.snapshot((previous) => (sameSnapshot(previous, next) ? previous : next));
	};
	/** Ask the service to keep waiting: what happens on a timed card is the user's doing, not an absence. */
	const hold = () => {
		void hostRef.current.bridge.hold().catch(() => undefined);
	};
	const tick = () => {
		const round = current;
		if (!round || !round.open || !round.running || round.deadline === null) {
			stopTimer();
			return;
		}
		round.remainingMs = Math.max(0, round.deadline - Date.now());
		publishSnapshot();
		if (round.remainingMs <= 0) void answer(null);
	};

	/** Deal one card and wait for its answer. */
	function openRound(detail: PreviewDetail, timeoutMs: number): Promise<PreviewReply | null> {
		// The previous card's work is finished: its send may return.
		if (current) closeRound(current);
		const answer = deferred<PreviewReply | null>();
		const settled = deferred<void>();
		// A round that ended by its deadline has no send to tell.
		settled.promise.catch(() => undefined);
		const timed = timeoutMs > 0;
		current = {
			nonce: detail.nonce,
			answered: answer.promise,
			resolveAnswer: answer.resolve,
			settled: settled.promise,
			resolveSettled: settled.resolve,
			rejectSettled: settled.reject,
			open: true,
			deadline: timed ? Date.now() + timeoutMs : null,
			remainingMs: timed ? timeoutMs : 0,
			running: timed,
		};
		stopTimer();
		if (timed) timer = setInterval(tick, TICK_MS);
		publishSnapshot();
		if (active) {
			view.phase('ready');
			view.detail(detail);
		}
		return answer.promise;
	}

	function closeRound(round: Round) {
		round.open = false;
		stopTimer();
		round.resolveSettled();
	}

	/** The result did not reach the reply: the card says why and waits for another try. */
	function rearm(round: Round, error: unknown) {
		stopTimer();
		round.open = false;
		round.rejectSettled(error);
		const answer = deferred<PreviewReply | null>();
		const settled = deferred<void>();
		settled.promise.catch(() => undefined);
		current = {
			...round,
			answered: answer.promise,
			resolveAnswer: answer.resolve,
			settled: settled.promise,
			resolveSettled: settled.resolve,
			rejectSettled: settled.reject,
			open: true,
			deadline: null,
			running: false,
		};
		publishSnapshot();
	}

	function answer(reply: PreviewReply | null): Promise<void> {
		const round = current;
		// The wait already ended (by the deadline, or with an earlier answer): there is nothing to answer.
		if (!round || !round.open) return Promise.resolve();
		round.open = false;
		stopTimer();
		round.resolveAnswer(reply);
		return round.settled;
	}

	function engage() {
		const round = current;
		// Only the first edit of a timed card freezes it: later ones find it frozen.
		if (!round || !round.open || !round.running) return;
		// Editing freezes the budget: the call keeps waiting while the user
		// writes, instead of ending under their hands.
		round.running = false;
		stopTimer();
		publishSnapshot();
		hold();
	}

	function takeTime() {
		const round = current;
		if (!round || !round.open || round.deadline === null) return;
		round.deadline = null;
		round.running = false;
		stopTimer();
		publishSnapshot();
		hold();
	}

	function dispose() {
		active = false;
		stopTimer();
		const round = current;
		if (!round) return;
		current = null;
		round.open = false;
		round.resolveAnswer(null);
		round.resolveSettled();
	}

	/** Return a card-less result (an empty deck). A reply that no longer waits hears nothing. */
	async function deliver(result: unknown): Promise<void> {
		if (!active) return;
		try {
			await hostRef.current.submit(result);
		} catch {
			return;
		}
		if (active) end(result);
	}

	function end(result: unknown) {
		const failed = asRecord(asRecord(result)?.error)?.message;
		view.settled(typeof failed === 'string' ? failed : null);
		view.phase('done');
	}

	/** Return the call's result; false when the card on screen has to try again. */
	async function finish(result: unknown): Promise<boolean> {
		const round = current;
		if (!round || !active) return true;
		try {
			await hostRef.current.submit(result);
		} catch (error) {
			if (active) rearm(round, error);
			return false;
		}
		if (!active) return true;
		closeRound(round);
		end(result);
		return true;
	}

	async function runCards(): Promise<void> {
		// A mount that is undone at once (React StrictMode in development) must never
		// reach the skill: two listings of a final review would open two reviews, and
		// the approval of either would then be refused as belonging to another.
		await new Promise((resolve) => setTimeout(resolve, 0));
		alive();
		const project = args.project.trim();
		if (!project) throw new ToolError('bad_project', BAD_PROJECT);

		async function saveReview(key: string, draft: Record<string, unknown>, state: ReviewState) {
			try {
				const out = asRecord(
					await invoke('draft.write', {
						project,
						kind: 'review',
						key,
						draft,
						base_version: state.baseVersion,
						session: session.id,
					}),
				);
				state.baseVersion = typeof out?.version === 'number' ? out.version : null;
				return { ok: true as const, version: state.baseVersion };
			} catch (error) {
				const refused = describe(error);
				if (refused.code === 'draft_conflict') {
					// The next save replaces the other session's draft, but only after
					// the user has been told and saves again.
					const latest = asRecord(asRecord(refused.details)?.current);
					state.baseVersion = typeof latest?.version === 'number' ? latest.version : null;
					return { ok: false as const, conflict: true, message: refused.message };
				}
				return { ok: false as const, conflict: false, message: refused.message };
			}
		}

		async function clearReview({
			key,
			version,
			every = false,
		}: {
			key: string;
			version: number | null;
			every?: boolean;
		}) {
			try {
				await invoke('draft.clear', {
					project,
					kind: 'review',
					...(every ? { all: true } : { key, base_version: version }),
				});
			} catch {
				// The verdict stands whether or not the consumed draft could be removed.
			}
		}

		async function renderBatch(
			batch: SlideListing[],
			failed: FailedPage[],
		): Promise<RenderedSlide[]> {
			const valid = batch.filter((slide) => slide.ok);
			// A failed page keeps its page number: the card names it and offers a fix.
			failed.push(
				...batch
					.filter((slide) => !slide.ok)
					.map(({ index, file, error }) => ({ index, file, error })),
			);
			if (!valid.length) return [];
			const data = asRecord(
				await invoke('preview.slide', {
					project,
					names: valid.map((slide) => slide.file),
					max_dimension: 1280,
					write: true,
				}),
			);
			const rendered: RenderedSlide[] = Array.isArray(data?.slides) ? data.slides : [];
			const indexes = new Map(valid.map((slide) => [slide.file, slide.index]));
			let remaining = MAX_TOTAL_BYTES;
			for (const slide of rendered) {
				slide.index = indexes.get(slide.file);
				if (!slide.svg) {
					failed.push({
						index: slide.index,
						file: slide.file,
						error: slide.error || 'Preview unavailable',
					});
				}
				const bytes = Number(slide.bytes) || byteLength(slide.svg || '');
				if (slide.svg && bytes > remaining) {
					slide.omitted = true;
					if (!slide.openable) {
						failed.push({
							index: slide.index,
							file: slide.file,
							error: 'Preview exceeds the card budget and has no sidebar resource',
						});
					}
					slide.svg = null;
				} else {
					remaining -= bytes;
				}
			}
			return rendered;
		}

		const purpose = resolvePurpose(args);
		// Only a stage preview is paced. The final review and the delivered view
		// wait: a wait that ended by itself would read as a decision nobody made.
		const budgetSeconds = purpose === 'stage' ? Math.max(0, Number(args.budget_s) || 0) : 0;
		const delivered = deliveredOf(args);
		const pages = args.pages ?? 'all';

		const listing = asRecord(
			await invoke('preview.slides', { project, purpose }),
		) as Listing | null;
		alive();
		const slides: SlideListing[] = listing?.slides || [];
		const empty = (reason: string) => ({
			status: 'empty',
			decision: 'none',
			purpose,
			reason,
			continue: purpose === 'stage',
			export_allowed: false,
			shown: 0,
			total: slides.length,
			failed: [],
		});
		if (!slides.length) {
			await deliver({
				...empty('no_pages'),
				note: `svg_output/ 里还没有页面。先完成至少一页再调用 ${TOOL}。`,
			});
			return;
		}
		const requested = parsePages(pages, slides.length);
		if (!requested.length) {
			await deliver(empty('no_matching_pages'));
			return;
		}

		const roster = new Map(
			slides.map((slide, position) => [slide.index ?? position + 1, slide.file]),
		);
		const byPage = new Map(
			slides.map((slide, position) => [slide.index ?? position + 1, slide]),
		);
		// A review draft belongs to one preview: its purpose and its exact pages.
		const key = await scopeHash(`${purpose}:${requested.join(',')}`);
		alive();
		const stored = listing?.review_drafts?.[key] ?? null;
		const restore = restoreReview(stored, { purpose, requested, slides });
		if (
			purpose === 'final' &&
			listing?.revision &&
			asRecord(stored?.draft)?.revision !== listing.revision
		) {
			restore.start = 0;
		}
		const absoluteProject =
			typeof listing?.project === 'string' ? listing.project.replace(/\\/g, '/') : null;
		const failed: FailedPage[] = [];
		const state: ReviewState = {
			page: restore.page,
			requests: restore.requests,
			error: null,
			errorKind: null,
			note: null,
			focus: restore.requests.length || restore.diff ? 'resume' : null,
			baseVersion: restore.version,
		};
		let shown = 0;
		let reasks = 0;
		const root = typeof listing?.workspace === 'string' ? listing.workspace : null;

		const render = async (pagesOfBatch: number[]) => {
			const rendered = await renderBatch(pick(pagesOfBatch, byPage), failed);
			alive();
			return rendered;
		};

		// A resumed review skips earlier cards, but their pages must still be
		// previewable before a whole-deck approval can permit export.
		if (purpose === 'final') {
			for (let offset = 0; offset < restore.start; offset += MAX_PAGES) {
				const preceding = requested.slice(
					offset,
					Math.min(offset + MAX_PAGES, restore.start),
				);
				const rendered = await render(preceding);
				shown += rendered.filter((slide) => slide.svg).length;
			}
		}

		for (let offset = restore.start; offset < requested.length; offset += MAX_PAGES) {
			const batch = requested.slice(offset, offset + MAX_PAGES);
			const more = offset + batch.length < requested.length;
			// Only the batch a (re)started preview opens on is paced.
			const batchBudget = offset === restore.start ? budgetSeconds : 0;
			const rendered = await render(batch);
			shown += rendered.filter((slide) => slide.svg).length;
			// Every verdict names the batch it was reached on.
			const base = {
				shown,
				total: slides.length,
				failed: [...failed],
				batch: { from: batch[0], to: batch[batch.length - 1], of: requested.length },
				delivered: delivered
					? deliveredTarget(root, delivered, listing?.workspace_alias)
					: null,
			};
			const coversDeck = requested.length === slides.length;
			const signature: PageSignature[] = batch.map((index) => ({
				index,
				file: roster.get(index) ?? null,
				mtime: byPage.get(index)?.mtime ?? null,
			}));
			const deal = (nonce: string) =>
				openRound(
					{
						view: 'preview',
						nonce,
						lang: 'zh',
						title: TITLES[purpose].zh,
						focus: state.focus,
						session,
						project: absoluteProject || project,
						projectName: (absoluteProject || project).split('/').pop() || project,
						preview: {
							pagePlan: listing?.page_plan,
							confirmedStyle: listing?.confirmed_style || null,
							assets: listing?.assets || [],
							purpose,
							slides: rendered,
							failed: [...failed],
							more,
							total: slides.length,
							requested: pages,
							batch: base.batch,
							signature,
							budget_s: batchBudget,
							delivered: base.delivered,
							draft:
								state.requests.length || restore.diff
									? {
											page: state.page,
											requests: state.requests,
											diff: restore.diff,
										}
									: null,
							error: state.error,
							errorKind: state.errorKind,
							errorDetail: state.note,
						},
					},
					batchBudget * 1000,
				);

			/** Read one answer into the next step: the next batch, a fresh card, or the call's result. */
			const judge = async (reply: PreviewReply | null) => {
				const verdict = await settle(reply, {
					purpose,
					more,
					coversDeck,
					requested,
					batch,
					roster,
					failed,
					state,
					nonce,
					save: () =>
						saveReview(
							key,
							{
								revision: listing?.revision,
								purpose,
								requested,
								start: offset,
								signature,
								page: state.page,
								requests: state.requests,
							},
							state,
						),
					approve: async () => {
						if (!listing?.revision) throw new Error('终审版本不可用，请更新配套技能');
						await invoke('preview.approve', {
							project,
							revision: listing.revision,
							pages: requested,
							review_id: listing.review_id,
							receipt: receipt(session.id, callId, nonce),
						});
					},
					consume: (every) => clearReview({ key, version: restore.version, every }),
				});
				alive();
				if (verdict.type === 'next') return 'next' as const;
				if (verdict.type !== 'reask') {
					const result = compact({ ...verdict.result, ...base });
					// The publish tool exports exactly the revision that was approved.
					if (verdict.result.export_allowed === true && listing?.revision) {
						result.revision = listing.revision;
					}
					return { result };
				}
				// An answer the loop cannot act on is answered with a fresh card
				// for the same batch, carrying the typed requests back.
				state.error = REFUSALS[verdict.reason] || null;
				state.errorKind = verdict.reason || null;
				state.note = verdict.note || null;
				if (verdict.requests) state.requests = verdict.requests;
				if (verdict.page) state.page = verdict.page;
				state.focus = 'error';
				reasks += 1;
				if (reasks < MAX_REASKS) return 'again' as const;
				return {
					result: compact({
						status: 'paused',
						decision: 'none',
						purpose,
						reason: 'untrusted_answers',
						continue: false,
						export_allowed: false,
						review: 'pending',
						draft_saved: false,
						...base,
					}),
				};
			};

			let nonce = newNonce();
			let reply = await deal(nonce);
			// A result the reply did not take waits here: whatever the user presses
			// next sends it again, since its work (an approval, a saved draft) is done.
			let undelivered: Record<string, unknown> | null = null;
			for (;;) {
				if (!undelivered) {
					const step = await judge(reply);
					if (step === 'next') break;
					if (step === 'again') {
						nonce = newNonce();
						reply = await deal(nonce);
						continue;
					}
					undelivered = step.result;
				}
				if (await finish(undelivered)) return;
				const round = current;
				if (!round) return;
				await round.answered;
			}
		}
		// Unreachable: a batch always settles the call.
		await deliver({
			status: 'paused',
			decision: 'none',
			purpose,
			reason: 'no_batch',
			continue: false,
			export_allowed: false,
		});
	}

	return {
		async start() {
			try {
				await runCards();
			} catch (error) {
				if (!active) return;
				stopTimer();
				// A card that was waiting for an answer it never got keeps its controls.
				if (current) {
					const round = current;
					current = null;
					round.open = false;
					round.rejectSettled(error);
				}
				await deliver(failure(error));
			}
		},
		answer,
		engage,
		takeTime,
		dispose,
	};
}

/** The preview loop as card state: `detail` is the card on screen, `send` answers it. */
export function usePreviewLoop(
	host: PluginHost,
	args: PreviewArgs,
): {
	detail: PreviewDetail | null;
	phase: PreviewPhase;
	/** Undefined until the call ended; then the reason it ended without a card, or null. */
	settled: string | null | undefined;
	carrier: CardCarrier;
	/** Answers the round on screen; rejects only when the reply could not take its result. */
	send: (reply: PreviewReply) => Promise<void>;
} {
	const [detail, setDetail] = useState<PreviewDetail | null>(null);
	const [phase, setPhase] = useState<PreviewPhase>('loading');
	const [snapshot, setSnapshot] = useState<CarrierSnapshot>(IDLE_SNAPSHOT);
	const [settled, setSettled] = useState<string | null>();
	// The host object is rebuilt on every render of the conversation, so the loop
	// takes the latest host as it comes and is keyed by the parked call it answers.
	const latest = useRef(host);
	const loop = useRef<LoopController | null>(null);
	useEffect(() => {
		latest.current = host;
	});
	const call = `${host.plugin}\n${host.session.sessionId}\n${host.toolCall.id}`;
	useEffect(() => {
		const run = createLoop(latest, args, {
			detail: setDetail,
			phase: setPhase,
			settled: setSettled,
			snapshot: setSnapshot,
		});
		loop.current = run;
		void run.start();
		return () => {
			run.dispose();
			loop.current = null;
		};
	}, [call, args]);

	const send = useCallback(async (reply: PreviewReply) => {
		await loop.current?.answer(reply);
	}, []);
	const engage = useCallback(() => loop.current?.engage(), []);
	const takeTime = useCallback(() => loop.current?.takeTime(), []);
	const carrier = useMemo<CardCarrier>(
		() => ({ snapshot, engage, takeTime }),
		[snapshot, engage, takeTime],
	);
	return { detail, phase, settled, carrier, send };
}
