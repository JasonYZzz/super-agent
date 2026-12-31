import { useQuery } from '@tanstack/react-query';
import { ListChecks } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { toast } from 'sonner';

import { client } from '@/api/client';
import { assistantScope, needsAttention, runApi, runHeading, type Run } from '@/api/runs';
import { Button } from '@/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { useHarnessCapabilities } from '@/hooks/useHarnessCapabilities';
import { useTranslation } from '@/i18n/useI18n';

const runPath = (run: Run) => `/chat/${run.agent_id}/${run.session_id}#${run.id}`;
const subject = (run: Run) => run.goal.split('\n')[0].slice(0, 80);

/**
 * Reminders for the owner's unfinished runs in every session: a count of what waits
 * on the user, a list that jumps back to each one, and a notice when a run in another
 * session starts waiting or finishes. Runs in the open session speak for themselves.
 *
 * It lives above `ChatViewport`, which remounts per session and would forget what it
 * had already announced.
 */
export function RunInbox({
	sessionId,
	agents,
}: {
	/** The session on screen, whose runs are not announced. */
	sessionId: string | null;
	agents: { id: string; data: { name: string } }[];
}) {
	const { t } = useTranslation();
	const navigate = useNavigate();
	const capabilities = useHarnessCapabilities();
	const inbox = useQuery({
		queryKey: ['run-inbox', ...assistantScope()],
		enabled: capabilities.data != null && capabilities.data.core_runs !== false,
		queryFn: ({ signal }) => runApi.open(signal),
		refetchInterval: 10_000,
	});
	const runs = inbox.data;
	const awaiting =
		runs?.filter(
			(run) =>
				needsAttention(run) ||
				(!['canceling', 'canceled', 'failed', 'succeeded'].includes(run.state) &&
					run.collaboration?.followups?.length),
		) ?? [];
	const [open, setOpen] = useState(false);
	const before = useRef<Map<string, Run> | null>(null);

	useEffect(() => {
		if (!runs) return;
		const now = new Map(runs.map((run) => [run.id, run]));
		const seen = before.current;
		before.current = now;
		if (!seen) return;
		for (const [id, run] of now) {
			const was = seen.get(id);
			if (run.session_id === sessionId || !needsAttention(run)) continue;
			if (!was || !needsAttention(was))
				toast.warning(t('run.inbox.needsYou'), {
					description: subject(run),
					action: { label: t('run.inbox.view'), onClick: () => navigate(runPath(run)) },
				});
		}
		for (const [id, run] of seen) {
			if (now.has(id) || run.session_id === sessionId) continue;
			void client
				.get<Run>(`/runs/${id}`, undefined, { silent: true })
				.then((final) => {
					const announce =
						final.state === 'succeeded'
							? toast.success
							: final.state === 'failed'
								? toast.error
								: null;
					// A cancellation is the user's own doing and needs no announcement.
					if (!announce) return;
					announce(
						final.state === 'succeeded' ? t('run.inbox.done') : t('run.inbox.failed'),
						{
							description: subject(final),
							action: {
								label: t('run.inbox.view'),
								onClick: () => navigate(runPath(final)),
							},
						},
					);
				})
				.catch(() => {});
		}
	}, [runs, sessionId, navigate, t]);

	if (capabilities.data == null || capabilities.data.core_runs === false) return null;
	const label = awaiting.length
		? t('run.inbox.count', { count: awaiting.length })
		: t('run.inbox.title');
	return (
		<Popover open={open} onOpenChange={setOpen}>
			<PopoverTrigger asChild>
				<Button
					type="button"
					variant="ghost"
					size="icon-sm"
					aria-label={label}
					title={label}
					className="relative"
				>
					<ListChecks />
					{awaiting.length > 0 && (
						<span
							aria-hidden="true"
							className="absolute -top-1 -right-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-primary px-1 text-[10px] font-semibold text-primary-foreground"
						>
							{awaiting.length}
						</span>
					)}
				</Button>
			</PopoverTrigger>
			<PopoverContent align="end" className="w-80 gap-1 p-1">
				<p className="px-2 pt-1.5 pb-1 text-xs font-medium text-muted-foreground">
					{t('run.inbox.title')}
				</p>
				{awaiting.length === 0 ? (
					<p className="px-2 pb-2 text-sm text-muted-foreground">
						{t('run.inbox.empty')}
					</p>
				) : (
					<ul className="max-h-80 overflow-y-auto">
						{awaiting.map((run) => (
							<li key={run.id}>
								<button
									type="button"
									className="grid w-full gap-0.5 rounded-lg px-2 py-1.5 text-left outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
									onClick={() => {
										setOpen(false);
										navigate(runPath(run));
									}}
								>
									<span className="flex items-baseline gap-2 text-sm">
										<span className="font-medium">{runHeading(run, t)}</span>
										<span className="truncate text-xs text-muted-foreground">
											{agents.find((a) => a.id === run.agent_id)?.data.name}
										</span>
									</span>
									<span className="truncate text-xs text-muted-foreground">
										{subject(run)}
										{run.collaboration?.followups?.map((f) => (
											<span className="block" key={f.id}>
												{
													run.collaboration?.steps.find(
														(s) => s.id === f.step,
													)?.name
												}{' '}
												· {t('delegation.' + f.cause)}
											</span>
										))}
									</span>
								</button>
							</li>
						))}
					</ul>
				)}
			</PopoverContent>
		</Popover>
	);
}
