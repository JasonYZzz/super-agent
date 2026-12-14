import { Link, useLocation, useSearchParams } from 'react-router-dom';

import { AssistantMenu } from './AssistantMenu';
import { AssistantRoster } from './AssistantRoster';
import { workPages } from './navigation';
import { Overview } from './Overview';
import { WorkList } from './WorkList';
import { getBaseUrl } from '@/api/client';
import { useHarnessCapabilities } from '@/hooks/useHarnessCapabilities';
import { useTranslation } from '@/i18n/useI18n';
import { PendingGroups } from '@/pages/groups';
import { ItemList } from '@/pages/groups/Collaboration';
import { useGroupMode, useCollaboration } from '@/pages/groups/data';

export function Workbench() {
	const { t } = useTranslation();
	const { pathname } = useLocation();
	const [params] = useSearchParams();
	const caps = useHarnessCapabilities();
	const mode = useGroupMode();
	const features = useCollaboration();
	const notes = params.get('view') === 'notifications';
	const requiresTasks = pathname === '/overview' || pathname === '/tasks';
	const title = workPages.find((page) => page.path === pathname)?.label ?? 'desk.assistants';
	const roster = <AssistantRoster />;
	return (
		<div className="h-full overflow-y-auto">
			<div className="mx-auto max-w-6xl px-4 py-6 sm:px-8 sm:py-10">
				{pathname === '/overview' && caps.data?.workbench_tasks ? (
					<Overview roster={roster} />
				) : (
					<>
						{pathname !== '/assistants' && (
							<header className="mb-6 border-b pb-5">
								<h1 className="text-3xl font-normal">{t(title)}</h1>
							</header>
						)}
						{pathname === '/assistants' ? (
							<AssistantMenu roster={roster} />
						) : !caps.data?.workbench ||
						  (requiresTasks && !caps.data.workbench_tasks) ? (
							<section>
								<p role="status">
									{t(
										'desk.' +
											(caps.isPending
												? 'loading'
												: caps.isError
													? 'failed'
													: 'oldService'),
									)}
								</p>
								<p className="my-2 break-all text-muted-foreground">
									{getBaseUrl()}
								</p>
								<button
									className="mr-4 underline"
									onClick={() => void caps.refetch()}
								>
									{t('desk.reload')}
								</button>
								<Link className="underline" to="/setup">
									{t('settings.changeConnection')}
								</Link>
							</section>
						) : pathname === '/tasks' ? (
							<>
								{!!features?.collaboration && mode !== 'off' && (
									<div className="mb-6">
										<ItemList write={mode === 'on'} />
									</div>
								)}
								<WorkList key="tasks" view="tasks" />
							</>
						) : pathname === '/deliveries' ? (
							<WorkList key="deliveries" view="deliveries" />
						) : (
							<>
								<div className="mb-5 flex gap-4 text-sm">
									<Link
										className={!notes ? 'font-semibold underline' : ''}
										to="/attention"
									>
										{t('desk.openItems')}
									</Link>
									<Link
										className={notes ? 'font-semibold underline' : ''}
										to="/attention?view=notifications"
									>
										{t('desk.notifications')}
									</Link>
								</div>
								<PendingGroups deliveries={notes} />
								<WorkList view={notes ? 'notifications' : 'attention'} />
							</>
						)}
					</>
				)}
			</div>
		</div>
	);
}
