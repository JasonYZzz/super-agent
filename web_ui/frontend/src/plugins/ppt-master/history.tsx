/**
 * How a finished ppt-master tool call reads in the conversation: one line
 * that says what the user decided, and the details behind it. A card only
 * exists while its call is pending, so this row is what remains of it.
 */

import { hostLang, strings } from './i18n';
import { parseResult, type ConfirmResult, type PreviewResult } from './results';
import { parseInput, toolArgClass, toolLabelClass } from '@/components/chat/tool-renderers/_shared';
import { defaultRenderBody } from '@/components/chat/tool-renderers/DefaultRenderer';
import type { ToolRenderer } from '@/components/chat/tool-renderers/types';

/** History words of the host's own; the skill's labels never cover a decision that was taken. */
interface Words {
	confirmDone: string;
	replan: string;
	reselect: string;
	confirmSaved: string;
	confirmLeft: string;
	confirmFailed: string;
	stage: string;
	approve: string;
	revise: string;
	skipped: string;
	paused: string;
	incomplete: string;
	closed: string;
	empty: string;
	saved: string;
	requests: string;
	wholeDeck: string;
	page: string;
}

const WORDS: Record<string, Words> = {
	zh: {
		confirmDone: '已确认演示方案',
		replan: '已请求重新规划页面',
		reselect: '返回第一阶段重新选版',
		confirmSaved: '演示方案待确认，草稿已保存',
		confirmLeft: '演示方案待确认',
		confirmFailed: '演示方案未能确认',
		stage: '第 {stage} 阶段',
		approve: '已批准整稿',
		revise: '提交了 {count} 条修改',
		skipped: '已跳过预览',
		paused: '审阅已暂停',
		incomplete: '预览未完成',
		closed: '已结束查看',
		empty: '没有可预览的页面',
		saved: '草稿已保存',
		requests: '修改要求',
		wholeDeck: '整份稿子',
		page: '第 {index} 页',
	},
	'zh-TW': {
		confirmDone: '已確認簡報方案',
		replan: '已要求重新規劃頁面',
		reselect: '返回第一階段重新選擇範本',
		confirmSaved: '簡報方案待確認，草稿已儲存',
		confirmLeft: '簡報方案待確認',
		confirmFailed: '簡報方案未能確認',
		stage: '第 {stage} 階段',
		approve: '已批准整稿',
		revise: '提交了 {count} 條修改',
		skipped: '已跳過預覽',
		paused: '審閱已暫停',
		incomplete: '預覽未完成',
		closed: '已結束查看',
		empty: '沒有可預覽的頁面',
		saved: '草稿已儲存',
		requests: '修改要求',
		wholeDeck: '整份稿子',
		page: '第 {index} 頁',
	},
	en: {
		confirmDone: 'Presentation plan confirmed',
		replan: 'Page replan requested',
		reselect: 'Returning to template selection',
		confirmSaved: 'Presentation plan pending, draft saved',
		confirmLeft: 'Presentation plan pending',
		confirmFailed: 'The presentation plan could not be confirmed',
		stage: 'Stage {stage}',
		approve: 'Approved the whole deck',
		revise: 'Requested {count} changes',
		skipped: 'Preview skipped',
		paused: 'Review paused',
		incomplete: 'Preview incomplete',
		closed: 'View ended',
		empty: 'No pages to preview',
		saved: 'Draft saved',
		requests: 'Change requests',
		wholeDeck: 'The whole deck',
		page: 'Page {index}',
	},
	ja: {
		confirmDone: 'プレゼンテーション案を確認しました',
		replan: 'ページの再構成を依頼しました',
		reselect: 'テンプレートを選び直す',
		confirmSaved: 'プレゼンテーション案は未確認、下書きを保存しました',
		confirmLeft: 'プレゼンテーション案は未確認',
		confirmFailed: 'プレゼンテーション案を確認できませんでした',
		stage: '第 {stage} 段階',
		approve: '全体を承認しました',
		revise: '{count} 件の修正を依頼しました',
		skipped: 'プレビューをスキップしました',
		paused: 'レビューを一時停止しました',
		incomplete: 'プレビューが完了していません',
		closed: '表示を終了しました',
		empty: 'プレビューするページがありません',
		saved: '下書きを保存しました',
		requests: '修正依頼',
		wholeDeck: 'スライド全体',
		page: '{index} ページ',
	},
};
function words(): Words {
	const lang = hostLang().split('-')[0];
	return WORDS[lang] ?? WORDS.zh;
}

const fill = (template: string, values: Record<string, unknown>) =>
	template.replace(/\{(\w+)\}/g, (_match, key: string) => String(values[key] ?? ''));

export const confirmHistory: ToolRenderer = {
	renderHeader(pair) {
		const result = parseResult<ConfirmResult>(pair.result?.output);
		const w = words();
		const label = !result
			? pair.result
				? w.confirmFailed
				: undefined
			: result.status === 'confirmed'
				? fill(w.confirmDone, {}) +
					(result.stage ? ` · ${fill(w.stage, { stage: result.stage })}` : '')
				: result.reason === 'replan'
					? w.replan
					: result.reason === 'reselect_template'
						? w.reselect
						: result.draft_saved
							? w.confirmSaved
							: w.confirmLeft;
		return (
			<>
				<span className={toolLabelClass}>{label ?? 'ppt_master_confirm'}</span>
				{result?.status === 'pending' && result.user_note ? (
					<span className={toolArgClass}>{result.user_note}</span>
				) : null}
			</>
		);
	},
	renderBody(pair, t) {
		const result = parseResult<ConfirmResult>(pair.result?.output);
		if (!result) return pair.result ? defaultRenderBody(pair, t) : null;
		return (
			<div className="space-y-3 rounded-lg border bg-background p-3">
				{result.result?.presentation_mode === 'deck_locked' && (
					<p className="text-sm">
						{[result.result.template_id, result.result.direction_name]
							.filter(Boolean)
							.join(' · ')}
					</p>
				)}
				{result.resume ? (
					<p className="text-xs text-muted-foreground">{result.resume}</p>
				) : null}
				{result.user_note ? (
					<div>
						<p className="text-xs text-muted-foreground">{result.user_note}</p>
					</div>
				) : null}
				{result.error ? (
					<p className="wrap-anywhere text-sm text-destructive">
						{result.error.code}: {result.error.message}
					</p>
				) : null}
			</div>
		);
	},
};

/** Which review a preview was, by the name the cards give it. */
function purposeName(purpose: string): string {
	const t = strings(hostLang());
	return (
		{ stage: t.purposeStage, final: t.purposeFinal, delivered: t.purposeDelivered }[
			purpose as 'stage' | 'final' | 'delivered'
		] ?? purpose
	);
}

export const previewHistory: ToolRenderer = {
	renderHeader(pair) {
		const result = parseResult<PreviewResult>(pair.result?.output);
		const w = words();
		const count = result?.requests?.length ?? 0;
		const purpose = String(result?.purpose ?? parseInput(pair.call.input).purpose ?? 'final');
		const label = !result
			? pair.result
				? fill(w.incomplete, {})
				: undefined
			: result.decision === 'approve'
				? fill(w.approve, {})
				: result.decision === 'revise'
					? fill(w.revise, { count })
					: ((
							{
								skipped: w.skipped,
								paused: w.paused,
								incomplete: w.incomplete,
								closed: w.closed,
								empty: w.empty,
							} as Record<string, string>
						)[result.status] ?? w.incomplete);
		// Until there is a result, the row reads like any tool's: its name, then its argument.
		if (!label) {
			return (
				<>
					<span className={toolLabelClass}>ppt_master_preview</span>
					<span className={toolArgClass}>{purpose}</span>
				</>
			);
		}
		return (
			<span className={toolLabelClass}>
				{label} · {purposeName(purpose)}
			</span>
		);
	},
	renderBody(pair, t) {
		const result = parseResult<PreviewResult>(pair.result?.output);
		if (!result) return pair.result ? defaultRenderBody(pair, t) : null;
		const w = words();
		return (
			<div className="space-y-3 rounded-lg border bg-background p-3">
				{result.requests?.length ? (
					<div>
						<p className="text-xs text-muted-foreground">{w.requests}</p>
						<ul className="mt-1 list-disc space-y-1 pl-5 text-sm">
							{result.requests.map((request, index) => (
								<li key={index} className="wrap-anywhere">
									{request.index == null
										? w.wholeDeck
										: fill(w.page, { index: request.index })}
									：{request.text}
								</li>
							))}
						</ul>
					</div>
				) : null}
				{result.draft_saved ? (
					<p className="text-xs text-muted-foreground">{w.saved}</p>
				) : null}
				{result.note ? <p className="wrap-anywhere text-sm">{result.note}</p> : null}
			</div>
		);
	},
};
