import type { ContentBlock } from '@agentscope-ai/agentscope/message';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { ChevronRight, CircleAlert, Clock3, LoaderCircle, Square } from 'lucide-react';
import { useEffect, useMemo, useState, type ReactNode } from 'react';

import {
	assistantScope,
	budgetShare,
	needsAttention,
	runApi,
	runHeading,
	terminal,
	type Run,
} from '@/api/runs';
import { ActivityDuration } from '@/components/chat/ASMessageBubble';
import { DelegationPanel } from '@/components/chat/DelegationPanel';
import { RunContextNote } from '@/components/chat/RunContextNote';
import {
	stageForToolName,
	stageOrder,
	type TimelineStageKind,
} from '@/components/chat/timeline-stage';
import { TimelineDot, TimelineStage } from '@/components/chat/TimelineStage';
import { useTranslation } from '@/i18n/useI18n';

// The server logs run-state transitions, not tool work: label them as system
// events instead of guessing a stage from the prose.
const eventStage = (state: string) => (state === 'succeeded' ? 'done' : 'system');

export function RunActivity({
	run,
	actions,
	error,
	dialogue,
	activityBlocks = [],
}: {
	run: Run;
	actions?: ReactNode;
	error?: string;
	dialogue?: ReactNode;
	/** Raw blocks already on screen, used to summarise the run without a fetch. */
	activityBlocks?: ContentBlock[];
}) {
	const { t } = useTranslation();
	const [open, setOpen] = useState(false);
	const { id, version, state, reason, result, progress } = run;
	// Once the run reaches a terminal state the record folds away: the answer
	// owns the screen, and expanding stays a deliberate audit action.
	useEffect(() => {
		if (terminal(state)) setOpen(false);
	}, [state]);
	const attention = needsAttention(run);
	const heading = runHeading(run, t);
	const Icon =
		{
			failed: CircleAlert,
			canceled: Square,
		}[state] ??
		(attention || state === 'retry_wait' || state === 'queued' ? Clock3 : LoaderCircle);
	const count = progress?.embedded;
	const total = progress?.total;
	// Spending is visible before the budget runs out, not only once it has.
	const share = budgetShare(run);
	const spent = share !== null && run.tokens > 0 ? Math.round(share * 100) : null;
	const calls = run.usage?.model_calls ?? 0;
	// A run that goes on until it is delivered has no budget to show: only what it spent.
	const spend =
		spent !== null ? (
			<span className="font-mono tabular-nums" title={t('run.budgetTooltip')}>
				{t('run.budget', { percent: spent })}
			</span>
		) : run.tokens > 0 ? (
			<span className="font-mono tabular-nums" title={t('run.usageTooltip')}>
				{t('run.usage', { count: run.tokens.toLocaleString() })}
			</span>
		) : null;
	const embedding =
		state === 'waiting_job' &&
		(!progress?.phase || progress.phase === 'engine') &&
		count != null &&
		total != null &&
		total > 0 &&
		count >= 0 &&
		count <= total;
	const history = useQuery({
		queryKey: ['assistant-events', ...assistantScope(), id, version],
		enabled: open,
		placeholderData: keepPreviousData,
		queryFn: async () => {
			const items = await runApi.events(id);
			while (items.length && items[items.length - 1].seq < version) {
				const next = await runApi.events(id, items[items.length - 1].seq);
				if (!next.length) break;
				items.push(...next);
			}
			return items.filter(
				(event, index) => event.detail && event.detail !== items[index - 1]?.detail,
			);
		},
	});
	const showDetail =
		Boolean(run.detail) &&
		run.detail !== heading &&
		state !== 'waiting_job' &&
		!(state === 'waiting_user' && ['consent', 'credential'].includes(reason ?? ''));

	// What the run actually did, counted from the blocks already rendered
	// below. This is the scannable answer to "how far along is it" without
	// opening the record, and needs no request of its own.
	const stageCounts = useMemo(() => {
		const counts = new Map<TimelineStageKind, number>();
		for (const block of activityBlocks) {
			if (block.type !== 'tool_call') continue;
			const stage = stageForToolName(block.name);
			counts.set(stage, (counts.get(stage) ?? 0) + 1);
		}
		return stageOrder
			.filter((stage) => counts.has(stage))
			.map((stage) => [stage, counts.get(stage) as number] as const);
	}, [activityBlocks]);

	return (
		<div className="min-w-0 text-sm">
			{run.collaboration && <DelegationPanel run={run} plan={run.collaboration} />}
			{result ? null : (
				<div className="grid gap-3 px-0 py-3">
					<div className="flex items-start gap-2.5">
						<Icon
							aria-hidden="true"
							className={`mt-0.5 size-4 shrink-0 ${
								state === 'failed'
									? 'text-destructive'
									: attention
										? 'text-semantic-warning'
										: Icon === LoaderCircle
											? 'text-muted-foreground motion-safe:animate-spin'
											: 'text-muted-foreground'
							}`}
						/>
						<div className="min-w-0" role="status">
							<p className="font-medium">{heading}</p>
							{showDetail && (
								<p className="mt-1 wrap-anywhere leading-relaxed text-muted-foreground">
									{run.detail}
								</p>
							)}
						</div>
					</div>
					{!terminal(state) && spent !== null && (
						<div className="grid gap-2">
							<div
								className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 text-xs"
								role="status"
							>
								<span id={`${id}-budget-label`}>{t('run.budgetLabel')}</span>
								<span
									className="font-mono tabular-nums text-muted-foreground"
									title={t('run.budgetTooltip')}
								>
									{spent}% · {run.tokens.toLocaleString()} /{' '}
									{run.limits?.tokens?.toLocaleString()}
								</span>
							</div>
							<progress
								aria-labelledby={`${id}-budget-label`}
								value={spent}
								max={100}
								className="h-1.5 w-full overflow-hidden rounded-full bg-muted accent-primary [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:bg-primary"
							/>
						</div>
					)}
					{embedding && (
						<div className="grid gap-2">
							<div
								className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 text-xs"
								role="status"
							>
								<span id={`${id}-embedding-label`}>{t('run.embeddingLabel')}</span>
								<span className="tabular-nums text-muted-foreground">
									{t('run.embeddingCount', {
										done: count.toLocaleString(),
										total: total.toLocaleString(),
									})}
								</span>
							</div>
							<progress
								aria-labelledby={`${id}-embedding-label`}
								value={count}
								max={total}
								className="h-1.5 w-full overflow-hidden rounded-full bg-muted accent-primary [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:bg-primary"
							/>
						</div>
					)}
					{actions}
					{error && (
						<p role="alert" className="wrap-anywhere text-sm text-destructive">
							{error}
						</p>
					)}
				</div>
			)}
			<details
				className={`group/activity ${result ? '' : 'border-t'}`}
				open={open}
				onToggle={(event) => setOpen(event.currentTarget.open)}
			>
				<summary className="flex min-h-8 cursor-pointer list-none flex-wrap items-center gap-x-2 gap-y-1 px-0 py-[var(--density-row-py)] text-xs text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
					<ChevronRight
						aria-hidden="true"
						className="size-3.5 shrink-0 motion-safe:transition-transform group-open/activity:rotate-90"
					/>
					{terminal(state) ? (
						<>
							<ActivityDuration
								blocks={activityBlocks}
								elapsed={run.updated - run.created}
							/>
							{spend}
						</>
					) : (
						<>
							<TimelineStage stage={state === 'succeeded' ? 'done' : 'thinking'} />
							<span className="font-medium">{t('run.record')}</span>
							{/* Stage breakdown: colour-coded counts of what the run did, so
					    the collapsed row answers "how far along" at a glance
					    instead of only after expanding. */}
							{stageCounts.length > 0 && (
								<span className="flex items-center gap-x-2">
									{stageCounts.map(([stage, count]) => (
										<TimelineStage key={stage} stage={stage} className="gap-1">
											<span className="font-mono tabular-nums">{count}</span>
										</TimelineStage>
									))}
								</span>
							)}
							{progress?.rows != null && (
								<span title={t('run.precheckTooltip')}>
									{t('run.precheck', { count: progress.rows.toLocaleString() })}
								</span>
							)}
							{run.round > 0 && (
								<span className="tabular-nums" title={t('run.roundTooltip')}>
									{t('run.rounds', { count: run.round })}
								</span>
							)}
							{spend}
						</>
					)}
				</summary>
				{open && (
					<div className="border-t px-0 py-3">
						{terminal(state) && (spent !== null || run.tokens > 0) && (
							<p className="mb-3 text-xs text-muted-foreground">
								{t('run.usageLine', {
									tokens: run.tokens.toLocaleString(),
									calls: calls.toLocaleString(),
									tools: (run.usage?.tool_calls ?? 0).toLocaleString(),
								})}
								{spent !== null && (
									<>
										{' · '}
										{t('run.budgetLabel')} {run.tokens.toLocaleString()} /{' '}
										{run.limits?.tokens?.toLocaleString()}
									</>
								)}
							</p>
						)}
						<RunContextNote run={run} />
						{dialogue && (
							<div className="mb-4 flex min-w-0 flex-col gap-3 border-b pb-4 text-sm text-foreground last:mb-0 last:border-b-0 last:pb-0">
								{dialogue}
							</div>
						)}
						{history.isPending && (
							<p role="status" className="text-muted-foreground">
								{t('run.loading')}
							</p>
						)}
						{history.isError && (
							<div className="flex flex-wrap items-center gap-2">
								<p role="alert">{t('run.loadError')}</p>
								<button
									type="button"
									className="cursor-pointer rounded-sm text-sm underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-ring"
									onClick={() => void history.refetch()}
								>
									{t('run.reload')}
								</button>
							</div>
						)}
						{history.isSuccess && !history.data.length && (
							<p className="text-muted-foreground">{t('run.empty')}</p>
						)}
						{history.data && history.data.length > 0 && (
							<ol
								className="ml-1.5 space-y-[var(--density-row-gap)] border-l pl-4"
								aria-label={t('run.record')}
							>
								{history.data.map((event) => (
									<li
										key={event.seq}
										className="relative flex flex-wrap items-baseline gap-x-3 gap-y-0.5"
									>
										{/* A real node rather than a `before:` pseudo-element, so
										    the rail carries the stage colour and a long run
										    reads as a coloured thread instead of grey ticks. */}
										<TimelineDot
											stage={eventStage(event.state)}
											className="absolute top-1.5 -left-[19.5px]"
										/>
										<time
											className="shrink-0 font-mono text-xs tabular-nums text-muted-foreground"
											dateTime={new Date(event.created * 1000).toISOString()}
										>
											{new Date(event.created * 1000).toLocaleTimeString()}
										</time>
										<TimelineStage stage={eventStage(event.state)} />
										<span className="min-w-0 flex-1 basis-44 wrap-anywhere leading-relaxed">
											{event.detail}
										</span>
									</li>
								))}
							</ol>
						)}
					</div>
				)}
			</details>
		</div>
	);
}
