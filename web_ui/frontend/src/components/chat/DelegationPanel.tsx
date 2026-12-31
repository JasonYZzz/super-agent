import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'react-router-dom';

import { client } from '@/api/client';
import { assistantScope, terminal, type Run } from '@/api/runs';
import { ProjectDesk } from '@/components/projects/ProjectDesk';
import { Button } from '@/components/ui/button';
import { useTranslation } from '@/i18n/useI18n';

type Plan = NonNullable<Run['collaboration']>;
type Report = {
	text: string;
	length: number;
	offset: number;
	limitations: string;
	evidence: string;
};

function History({ root, step }: { root: string; step: string }) {
	const { t } = useTranslation();
	const [open, setOpen] = useState(false);
	const query = useQuery({
		enabled: open,
		queryKey: ['member-history', ...assistantScope(), root],
		queryFn: () =>
			client.get<{
				revisions: { version: number; action: string; actor: string; target?: string }[];
			}>(root + '/collaboration/audit'),
	});
	return (
		<details onToggle={(e) => setOpen(e.currentTarget.open)}>
			<summary className="cursor-pointer">{t('collab.history')}</summary>
			{query.error ? (
				<p role="alert">{t('delegation.error')}</p>
			) : (
				query.data?.revisions
					.filter((r) => !r.target || r.target === step)
					.map((r) => (
						<p key={r.version}>
							v{r.version} · {r.actor} ·{' '}
							{t('delegation.' + r.action, { defaultValue: r.action })}
						</p>
					))
			)}
		</details>
	);
}

function Evidence({ url }: { url: string }) {
	const { t } = useTranslation();
	const [offset, setOffset] = useState<number | null>(null);
	const { data, error, isFetching } = useQuery({
		queryKey: ['member-report', ...assistantScope(), url, offset],
		enabled: offset !== null,
		queryFn: () => client.get<Report>(url + '?offset=' + offset),
	});
	return (
		<>
			<button
				type="button"
				className="underline"
				aria-expanded={offset !== null}
				onClick={() => setOffset(offset === null ? 0 : null)}
			>
				{t('delegation.report')}
			</button>
			{error && <span role="alert">{t('delegation.error')}</span>}
			{data && offset !== null && (
				<div className="max-h-64 overflow-auto whitespace-pre-wrap rounded-md bg-muted p-3">
					<p>{data.text}</p>
					<p>{data.evidence}</p>
					<p>{data.limitations}</p>
					<small>
						{offset + 1}–{offset + Array.from(data.text).length} / {data.length}
					</small>
					{offset + 4000 < data.length && (
						<Button
							size="sm"
							type="button"
							disabled={isFetching}
							onClick={() => setOffset(offset + 4000)}
						>
							{t('delegation.next')}
						</Button>
					)}
				</div>
			)}
		</>
	);
}

export function DelegationPanel({ run, plan }: { run: Run; plan: Plan }) {
	const { t } = useTranslation();
	const cache = useQueryClient();
	const [busy, setBusy] = useState(false);
	const [failed, setFailed] = useState(false);
	const [reason, setReason] = useState('');
	const [agent, setAgent] = useState('');
	const [grant, setGrant] = useState('');
	const root = '/runs/' + run.id;
	const active =
		!terminal(run.state) &&
		['running', 'waiting_user', 'canceling'].includes(run.state) &&
		plan.phase !== 'reviewing';
	const caps = useQuery({
		queryKey: ['multi-bot', ...assistantScope()],
		enabled: active,
		queryFn: () => client.get<{ multi_bot?: { actions: boolean } }>('/workbench/capabilities'),
	});
	const controls = active && caps.data?.multi_bot?.actions;
	const roster = useQuery({
		queryKey: ['delegation-roster', ...assistantScope(), run.id, run.version],
		enabled: !!controls,
		queryFn: () =>
			client.get<{ roster: { agent_id: string; name: string }[] }>(root + '/collaboration'),
	});
	async function act(action: string, step?: string) {
		setFailed(false);
		setBusy(true);
		try {
			await client.post(
				root +
					(step
						? '/delegations/' + step + '/actions'
						: '/reviews/' + plan.review_id + '/decision'),
				{
					action,
					version: run.version,
					request_id: crypto.randomUUID(),
					reason: reason.trim(),
					agent_id: action === 'reassign' ? agent : undefined,
					grant:
						['reassign', 'supplement', 'retry'].includes(action) &&
						plan.steps.some((s) => s.id === step && s.project)
							? grant.trim() || undefined
							: undefined,
				},
			);
			setReason('');
			setGrant('');
		} catch {
			setFailed(true);
		} finally {
			setBusy(false);
			await cache.invalidateQueries({ queryKey: ['assistant-turns', ...assistantScope()] });
		}
	}
	function button(action: string, step?: string) {
		return (
			<Button
				key={action}
				type="button"
				size="sm"
				variant="outline"
				disabled={busy || !reason.trim() || (action === 'reassign' && !agent)}
				onClick={() => void act(action, step)}
			>
				{t('delegation.' + action)}
			</Button>
		);
	}
	return (
		<details
			data-delegation-run={run.id}
			data-version={run.version}
			className="my-2 rounded-lg border p-3 text-xs"
			open={
				run.reason === 'members' ||
				plan.steps.some((s) => s.state === 'waiting_reconciliation')
			}
		>
			<summary className="cursor-pointer font-medium" aria-live="polite">
				{plan.responded}/{plan.required} {t('delegation.responses')} · {plan.accepted}{' '}
				{t('delegation.accepted')} ·{' '}
				{plan.member_tokens === null
					? t('delegation.unknownUsage')
					: plan.member_tokens + ' tokens'}
			</summary>
			{plan.member_usage && (
				<div className="my-2 grid gap-1 text-muted-foreground">
					<p>
						{t('delegation.charges', {
							settled: plan.member_usage.settled,
							reserved: plan.member_usage.reserved,
							unknown: plan.member_usage.unknown,
						})}
						{!!plan.member_call_limit && (
							<> · {t('delegation.limit', { count: plan.member_call_limit })}</>
						)}
					</p>
					<p>
						{t('delegation.rootTokens')}{' '}
						{plan.root_usage?.total_tokens ?? t('delegation.unknown')} ·{' '}
						{t('delegation.cost')} {plan.root_usage?.cost ?? t('delegation.unknown')}
					</p>
				</div>
			)}
			{plan.root_deadline && (
				<p>
					{t('delegation.rootDue')} {new Date(plan.root_deadline * 1000).toLocaleString()}
				</p>
			)}
			{controls && (
				<div className="mt-3 flex flex-wrap gap-2">
					<input
						className="min-w-0 flex-1 rounded border p-2"
						value={reason}
						onChange={(e) => setReason(e.target.value)}
						placeholder={t('delegation.comment')}
						aria-label={t('delegation.comment')}
						maxLength={2000}
					/>
					<select
						className="max-w-full rounded border p-2"
						value={agent}
						onChange={(e) => setAgent(e.target.value)}
						aria-label={t('delegation.reassign')}
					>
						<option value="">{t('delegation.reassign')}</option>
						{roster.data?.roster.map((a) => (
							<option key={a.agent_id} value={a.agent_id}>
								{a.name} · {a.agent_id.slice(-8)}
							</option>
						))}
					</select>
				</div>
			)}
			{controls &&
				plan.steps.some(
					(s) =>
						s.project &&
						[
							'canceled',
							'revoked',
							'failed',
							'blocked',
							'decline',
							'insufficient',
						].includes(s.state),
				) && (
					<label>
						{t('collab.replaceGrant')}
						<input
							className="w-full rounded border p-2"
							value={grant}
							onChange={(e) => setGrant(e.target.value)}
						/>
					</label>
				)}
			<ul className="divide-y">
				{plan.steps.map((s) => (
					<li className="grid min-w-0 grid-cols-1 gap-1 wrap-anywhere py-3" key={s.id}>
						<div className="flex flex-wrap justify-between gap-2 font-medium">
							{s.session_id ? (
								<Link
									className="underline"
									to={'/chat/' + s.agent_id + '/' + s.session_id + '#' + s.run_id}
								>
									{s.name} · #{s.attempt}
								</Link>
							) : (
								s.name
							)}
							<span>{t('delegation.' + s.state, { defaultValue: s.state })}</span>
						</div>
						<p>{s.goal}</p>
						<p>
							{[
								s.label,
								s.stage && t('collab.' + s.stage, { defaultValue: s.stage }),
								s.runtime,
								s.effort,
								s.access && t('collab.' + s.access, { defaultValue: s.access }),
								s.tokens != null ? s.tokens + ' tokens' : undefined,
								s.started_at &&
									Math.max(
										0,
										Math.round((s.finished_at ?? run.updated) - s.started_at),
									) + 's',
							]
								.filter(Boolean)
								.join(' · ')}
						</p>
						{!!s.depends_on?.length && (
							<span>
								{t('collab.depends')} · {s.depends_on.join(', ')}
							</span>
						)}
						{!!s.paths?.length && (
							<details>
								<summary className="cursor-pointer">
									{t('collab.paths')} · {s.paths.length}
								</summary>
								{s.paths.map((path) => (
									<p key={path}>{path}</p>
								))}
							</details>
						)}
						{!!s.artifacts?.length && (
							<p>
								{t('collab.files')} · {s.artifacts.join(', ')}
							</p>
						)}
						{s.project && <ProjectDesk project={s.project} worker={s.run_id} />}
						<History root={root} step={s.id} />
						<small>
							{s.model}
							{s.model_source && (
								<>
									{' '}
									·{' '}
									{t('delegation.source_' + s.model_source, {
										defaultValue: s.model_source,
									})}
								</>
							)}
							{s.acceptance && ' · ' + s.acceptance}
						</small>
						{controls &&
							run.state !== 'canceling' &&
							s.approval_pending &&
							!s.overdue &&
							button('approve', s.id)}
						{s.reason && <p>{s.reason}</p>}
						<span className={s.overdue ? 'text-destructive' : 'text-muted-foreground'}>
							{s.deadline_kind
								? t('delegation.' + s.deadline_kind + 'Due')
								: t('delegation.due')}{' '}
							{new Date(s.deadline * 1000).toLocaleString()}
						</span>
						{s.last_reminder && (
							<span>
								{t('delegation.reminded')}{' '}
								{new Date(s.last_reminder * 1000).toLocaleString()}
							</span>
						)}
						{s.digest && !['revoked', 'canceled'].includes(s.state) && (
							<Evidence
								url={root + '/delegations/' + s.id + '/reports/' + s.attempt}
							/>
						)}
						{controls && s.state === 'waiting_reconciliation' && (
							<div>
								<p>{t('delegation.reconcileHint')}</p>
								{button('reconcile', s.id)}
							</div>
						)}
						{controls && run.state !== 'canceling' && !s.reconciled && (
							<div className="flex flex-wrap gap-1">
								{(['running', 'pending', 'waiting_user'].includes(s.state)
									? ['remind', 'extend', 'cancel']
									: [
												'failed',
												'revoked',
												'blocked',
												'decline',
												'insufficient',
												'canceled',
										  ].includes(s.state)
										? ['retry', 'supplement', 'reassign']
										: []
								).map((a) => button(a, s.id))}
							</div>
						)}
					</li>
				))}
			</ul>
			{Object.entries(plan.conflicts ?? {}).map(([topic, claims]) => (
				<div key={topic} className="my-2 rounded-md border p-2">
					<strong>
						{t('delegation.conflict')} · {topic}
					</strong>
					{claims.map((c) => (
						<p key={c.step}>
							{c.name} · {c.value} · {c.digest.slice(0, 8)}
						</p>
					))}
				</div>
			))}
			{plan.resolution && (
				<p>
					{t('delegation.resolved')} {plan.resolution.reason}
				</p>
			)}
			{controls && run.state !== 'canceling' && plan.phase === 'decision' && (
				<div className="flex flex-wrap gap-2">
					{Object.keys(plan.conflicts ?? {}).length && !plan.resolution
						? button('resolve')
						: button('accept_partial')}
					{button('reject')}
				</div>
			)}
			{failed && <p role="alert">{t('delegation.error')}</p>}
		</details>
	);
}
