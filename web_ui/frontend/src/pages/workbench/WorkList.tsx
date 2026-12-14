import { useInfiniteQuery, useQueryClient } from '@tanstack/react-query';
import { Download } from 'lucide-react';
import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';

import { LedgerForm } from './LedgerForm';
import { assistantScope, runApi, runHeading } from '@/api/runs';
import { workbenchApi, taskPath, type WorkView } from '@/api/workbench';
import { RunActivity } from '@/components/chat/RunActivity';
import { DocumentPreview } from '@/components/dialog/DocumentPreview';
import { Button } from '@/components/ui/button';
import { useAgents } from '@/hooks/useAgents';
import { useHarnessCapabilities } from '@/hooks/useHarnessCapabilities';
import { useTranslation } from '@/i18n/useI18n';
import { CreateScheduleDialog } from '@/pages/schedule/create-schedule-dialog';

function midnight(date: string, nextDay = false) {
	const day = new Date(date + 'T00:00:00');
	if (nextDay) day.setDate(day.getDate() + 1);
	return String(day.getTime() / 1000);
}
const phases = [
	['', 'desk.allStates'],
	['active', 'desk.active'],
	['waiting', 'desk.waiting'],
	['succeeded', 'run.state.succeeded'],
	['failed', 'run.state.failed'],
	['canceled', 'run.state.canceled'],
] as const;

export function WorkList({ view }: { view: WorkView }) {
	const { t } = useTranslation();
	const cache = useQueryClient();
	const [params, setParams] = useSearchParams();
	const resultsOnly = params.get('results_only') === 'true';
	const tasks = view === 'tasks';
	const term = (params.get('q') ?? '').slice(0, 200);
	const phase = phases.find(([value]) => value === params.get('phase'))?.[0] ?? '';
	function setFilter(name: string, value: string) {
		setParams(
			(current) => {
				const next = new URLSearchParams(current);
				if (value) next.set(name, value);
				else next.delete(name);
				return next;
			},
			{ replace: true },
		);
	}
	const start = params.get('from') ?? '';
	const end = params.get('until') ?? '';
	const ownerAgent = params.get('agent') ?? '';
	const { agents } = useAgents();
	const capabilities = useHarnessCapabilities();
	const [schedule, setSchedule] = useState<{ agentId: string; goal: string } | null>(null);
	const [unread, setUnread] = useState(false);
	const [error, setError] = useState('');
	const filters: Record<string, string> = {};
	if (ownerAgent) filters.agent_id = ownerAgent;
	if (view === 'notifications' && unread) filters.unread = 'true';
	if (view === 'deliveries' && resultsOnly) filters.results_only = 'true';
	if (tasks && phase) filters.phase = phase;
	if (tasks || view === 'deliveries') {
		if (term.trim()) filters.q = term.trim();
		if (start && Number.isFinite(Number(midnight(start)))) filters.since = midnight(start);
		if (end && Number.isFinite(Number(midnight(end, true))))
			filters.until = midnight(end, true);
	}
	const query = useInfiniteQuery({
		queryKey: ['work-records', ...assistantScope(), view, filters],
		initialPageParam: undefined as string | undefined,
		queryFn: ({ pageParam }) => workbenchApi.records(view, filters, pageParam),
		getNextPageParam: (last) => last.next ?? undefined,
		refetchInterval: 10000,
	});
	const items = query.data?.pages.flatMap((page) => page.items) ?? [];
	const groups = new Map<string, typeof items>();
	for (const item of items) {
		const r = item.run;
		const key =
			view !== 'attention'
				? ''
				: r.state === 'waiting_reconciliation'
					? 'reconcile'
					: r.reason === 'team_retry'
						? 'retry'
						: ['approval', 'team_approval', 'consent', 'outline'].includes(
									r.reason ?? '',
							  )
							? 'approve'
							: 'supply';
		if (!groups.has(key)) groups.set(key, []);
		groups.get(key)!.push(item);
	}
	async function read(id: string, seq: number) {
		try {
			await workbenchApi.read(id, seq);
			await cache.invalidateQueries({
				queryKey: ['work-records', ...assistantScope(), 'notifications'],
			});
		} catch (e) {
			setError(String(e));
		}
	}
	return (
		<section className="min-w-0 space-y-3">
			{schedule && (
				<CreateScheduleDialog
					open
					initial={schedule}
					onOpenChange={(open) => {
						if (!open) setSchedule(null);
					}}
				/>
			)}
			{(tasks || view === 'deliveries') && (
				<div className="flex flex-wrap items-end gap-3 rounded-xl border bg-card p-4 text-sm">
					<label className="grid gap-1">
						{t('desk.search')}
						<input
							type="search"
							maxLength={200}
							className="rounded border bg-card p-2"
							value={term}
							onChange={(e) => setFilter('q', e.target.value)}
						/>
					</label>
					{view === 'deliveries' && capabilities.data?.conversation_outputs && (
						<label className="flex items-center gap-2">
							<input
								type="checkbox"
								checked={resultsOnly}
								onChange={(e) =>
									setFilter('results_only', e.target.checked ? 'true' : '')
								}
							/>
							{t('textInput.resultsOnly')}
						</label>
					)}
					{tasks && (
						<label className="grid gap-1">
							{t('desk.phase')}
							<select
								value={phase}
								onChange={(e) => setFilter('phase', e.target.value)}
								className="rounded border bg-card p-2"
							>
								{phases.map(([value, label]) => (
									<option key={value} value={value}>
										{t(label)}
									</option>
								))}
							</select>
						</label>
					)}
					<label className="grid gap-1">
						{t('desk.from')}
						<input
							type="date"
							className="rounded border bg-card p-2"
							value={start}
							max={end || undefined}
							onChange={(e) => setFilter('from', e.target.value)}
						/>
					</label>
					<label className="grid gap-1">
						{t('desk.until')}
						<input
							type="date"
							className="rounded border bg-card p-2"
							value={end}
							min={start || undefined}
							onChange={(e) => setFilter('until', e.target.value)}
						/>
					</label>
					<label className="grid gap-1">
						{t('run.owner')}
						<select
							className="rounded border bg-card p-2"
							value={ownerAgent}
							onChange={(e) => setFilter('agent', e.target.value)}
						>
							<option value="">{t('run.allAgents')}</option>
							{agents.map((a) => (
								<option value={a.id} key={a.id}>
									{a.data.name}
								</option>
							))}
						</select>
					</label>
					{(term || phase || start || end || ownerAgent) && (
						<Button
							variant="ghost"
							size="sm"
							onClick={() => setParams({}, { replace: true })}
						>
							{t('desk.clearFilters')}
						</Button>
					)}
				</div>
			)}
			{view === 'notifications' && (
				<label className="inline-flex items-center gap-2 text-sm">
					<input
						type="checkbox"
						checked={unread}
						onChange={(e) => setUnread(e.target.checked)}
					/>
					{t('desk.unreadOnly')}
				</label>
			)}
			{query.isPending && <p role="status">{t('desk.loading')}</p>}
			{(error || query.error) && (
				<p role="alert" className="text-destructive">
					{error || String(query.error)}
				</p>
			)}
			{query.isSuccess && !items.length && (
				<p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
					{t('desk.empty_' + view)}
				</p>
			)}
			{Array.from(groups, ([group, rows]) => (
				<div key={group}>
					{group && <h3 className="mb-1 font-medium">{t('desk.' + group)}</h3>}
					<ul className="divide-y rounded-lg border bg-card px-4">
						{rows.map(({ run, at, seq, read: seen, notice }) => (
							<li
								key={view === 'notifications' ? run.id + '-' + seq : run.id}
								className="space-y-2 py-4"
							>
								<div className="flex flex-wrap justify-between gap-2">
									<Link
										className="break-all font-medium hover:underline"
										to={taskPath(run)}
									>
										{run.goal}
									</Link>
									<time
										className="text-xs text-muted-foreground"
										dateTime={new Date(at * 1000).toISOString()}
									>
										{new Date(at * 1000).toLocaleString()}
									</time>
								</div>
								<p className="break-words text-sm text-muted-foreground">
									{agents.find((a) => a.id === run.agent_id)?.data.name ??
										run.agent_id}
									{(!tasks || run.result) &&
										' · ' + (notice || runHeading(run, t))}
									{run.team &&
										' · ' + t('desk.revision', { n: run.team.revision })}
								</p>
								{view === 'deliveries' && run.result?.conclusion && (
									<p className="whitespace-pre-wrap break-words">
										{run.result.conclusion}
									</p>
								)}
								{tasks && <RunActivity run={run} />}
								<div className="flex flex-wrap items-center gap-3 text-sm">
									<Link className="underline" to={taskPath(run)}>
										{t(
											group === 'approve'
												? 'desk.review'
												: group === 'retry'
													? 'desk.retry'
													: group === 'supply'
														? 'desk.supply'
														: 'desk.original',
										)}
									</Link>
									{group === 'reconcile' && (
										<span>
											{t(
												query.data?.pages[0].admin
													? 'desk.adminReconcile'
													: 'desk.askAdmin',
											)}
										</span>
									)}
									{group === 'reconcile' && query.data?.pages[0].admin && (
										<LedgerForm
											run={run}
											refresh={() => void query.refetch()}
										/>
									)}
									{(tasks || view === 'deliveries') &&
										run.state === 'succeeded' &&
										!run.team &&
										capabilities.data?.scheduler_running_on_instance && (
											<button
												className="underline"
												onClick={() =>
													setSchedule({
														agentId: run.agent_id,
														goal: run.goal,
													})
												}
											>
												{t('run.repeat')}
											</button>
										)}
									{(view === 'deliveries' || tasks) &&
										run.result?.delivery?.map((file) => (
											<div
												className="inline-flex min-w-0 flex-wrap items-center gap-2"
												key={file}
											>
												<DocumentPreview
													name={file}
													load={(signal) =>
														runApi.file(run.id, file, signal)
													}
												/>
												<button
													className="inline-flex items-center gap-1 underline"
													onClick={() =>
														runApi
															.download(run.id, file)
															.catch((e) => setError(String(e)))
													}
												>
													<Download size={14} />
													{file}
												</button>
											</div>
										))}
									{view === 'notifications' &&
										(seen ? (
											<span>{t('desk.seen')}</span>
										) : (
											<button
												className="underline"
												onClick={() => void read(run.id, seq)}
											>
												{t('desk.markRead')}
											</button>
										))}
								</div>
							</li>
						))}
					</ul>
				</div>
			))}
			{query.hasNextPage && (
				<Button
					variant="outline"
					disabled={query.isFetchingNextPage}
					onClick={() => void query.fetchNextPage()}
				>
					{t('desk.more')}
				</Button>
			)}
		</section>
	);
}
