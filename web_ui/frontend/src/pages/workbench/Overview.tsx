import { useQuery } from '@tanstack/react-query';
import { ArrowRight, Inbox, Layers, PackageCheck, Plus } from 'lucide-react';
import { Link } from 'react-router-dom';

import { assistantScope, runHeading } from '@/api/runs';
import { taskPath, workbenchApi } from '@/api/workbench';
import { BotAvatar } from '@/components/form/BotAvatar';
import { Button } from '@/components/ui/button';
import { useTranslation } from '@/i18n/useI18n';

const sections = [
	{ view: 'attention', title: 'attention', icon: Inbox, path: '/attention' },
	{ view: 'tasks', title: 'active', icon: Layers, path: '/tasks?phase=active' },
	{ view: 'deliveries', title: 'deliveries', icon: PackageCheck, path: '/deliveries' },
] as const;

function BriefSection({ section }: { section: (typeof sections)[number] }) {
	const { t } = useTranslation();
	const { view, title, icon: Icon, path } = section;
	const query = useQuery({
		queryKey: ['work-brief', ...assistantScope(), view],
		queryFn: () =>
			workbenchApi.records(view, {
				limit: '3',
				with_total: 'true',
				...(view === 'tasks' && { phase: 'active' }),
			}),
		refetchInterval: 10000,
	});
	return (
		<section className="min-w-0">
			<header className="flex items-center gap-2 border-b pb-3">
				<Icon size={18} aria-hidden="true" />
				<h2 className="text-lg font-medium">{t('desk.' + title)}</h2>
				{query.data && (
					<span className="text-sm tabular-nums text-muted-foreground">
						{query.data.total}
					</span>
				)}
				<Link
					className="ml-auto inline-flex items-center gap-1 text-sm hover:underline"
					to={path}
					aria-label={t('desk.viewSection', { name: t('desk.' + title) })}
				>
					{t('desk.viewAll')}
					<ArrowRight size={14} />
				</Link>
			</header>
			{query.isPending && (
				<p role="status" className="py-4">
					{t('desk.loading')}
				</p>
			)}
			{query.isError && (
				<p role="alert" className="py-4">
					{String(query.error)}{' '}
					<button className="underline" onClick={() => void query.refetch()}>
						{t('desk.reload')}
					</button>
				</p>
			)}
			{query.data?.items.length === 0 && (
				<p className="py-5 text-sm text-muted-foreground">
					{t('desk.empty_' + (view === 'tasks' ? 'active' : view))}
				</p>
			)}
			<ul className="divide-y">
				{query.data?.items.map(({ run }) => (
					<li key={run.id}>
						<Link
							to={taskPath(run)}
							className="group flex items-center gap-3 rounded-sm py-3.5"
						>
							<BotAvatar agent={run.agent_id} name={run.goal} />
							<span className="grid min-w-0 flex-1 gap-1">
								<span className="truncate text-sm font-medium group-hover:underline">
									{(view === 'deliveries' && run.result?.delivery?.[0]) ||
										run.goal}
								</span>
								<span className="truncate text-xs text-muted-foreground">
									{view === 'deliveries' ? run.goal : runHeading(run, t)}
								</span>
							</span>
							<ArrowRight size={15} className="shrink-0 text-muted-foreground" />
						</Link>
					</li>
				))}
			</ul>
		</section>
	);
}

export function Overview({ roster }: { roster: React.ReactNode }) {
	const { t, i18n } = useTranslation();
	return (
		<>
			<header className="mb-8 flex flex-wrap items-end justify-between gap-4">
				<div>
					<h1 className="text-3xl font-normal">{t('desk.overview')}</h1>
					<p className="mt-2 text-sm text-muted-foreground">
						{new Intl.DateTimeFormat(i18n.language, { dateStyle: 'full' }).format(
							new Date(),
						)}
					</p>
				</div>
				<Button asChild>
					<Link to="/assistants#roster">
						<Plus />
						{t('desk.delegateTask')}
					</Link>
				</Button>
			</header>
			<div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1.5fr)_minmax(15rem,1fr)]">
				<div className="grid gap-8 rounded-xl border bg-card p-4 sm:p-6">
					{sections.slice(0, 2).map((section) => (
						<BriefSection key={section.view} section={section} />
					))}
				</div>
				<div className="rounded-xl border bg-card p-4 sm:p-6">
					<BriefSection section={sections[2]} />
				</div>
			</div>
			<section className="mt-8">
				<h2 className="mb-3 text-lg font-medium">{t('desk.roster')}</h2>
				{roster}
			</section>
		</>
	);
}
