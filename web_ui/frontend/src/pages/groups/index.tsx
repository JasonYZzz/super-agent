import { MessagesSquare, Plus } from 'lucide-react';
import { useState } from 'react';
import { Link, useParams } from 'react-router-dom';

import { useGroupMode, useGroups, useActions, type Group } from './data';
import { EditGroup } from './EditGroup';
import { Invitations } from './Extensions';
import { Timeline } from './Timeline';
import { BotAvatar } from '@/components/form/BotAvatar';
import { Button } from '@/components/ui/button';
import { useTranslation } from '@/i18n/useI18n';
import { cn } from '@/lib/utils';

export function PendingGroups({ deliveries = false }: { deliveries?: boolean }) {
	const { t } = useTranslation();
	const actions = useActions(deliveries);
	return (
		<div className="divide-y">
			{actions.data?.map((item) => (
				<Link
					className="flex items-center justify-between gap-3 py-3 text-sm hover:underline"
					key={item.id}
					to={'/groups/' + item.room + '?post=' + item.post}
				>
					<span>
						{t('groups.title')} · {item.name}
					</span>
					<span>{t('groups.' + item.state)}</span>
				</Link>
			))}
		</div>
	);
}

export function Groups() {
	const { t } = useTranslation();
	const { rid } = useParams();
	const mode = useGroupMode();
	const { data: list, error } = useGroups();
	const [dialog, setDialog] = useState<Group | 'new' | null>(null);
	if (mode === 'off') return <p className="p-6">{t('groups.groups_disabled')}</p>;
	return (
		<div className="flex h-full min-w-0">
			<aside
				className={cn(
					'w-full shrink-0 overflow-auto border-r bg-background px-3 py-4 md:w-64',
					rid && 'hidden md:block',
				)}
			>
				<header className="mb-4 flex items-center justify-between px-2">
					<h1 className="text-xl font-semibold">{t('groups.title')}</h1>
					{mode === 'on' && (
						<Button
							size="icon"
							aria-label={t('groups.create')}
							onClick={() => setDialog('new')}
						>
							<Plus />
						</Button>
					)}
				</header>
				<Invitations />
				{error && <p role="alert">{String(error)}</p>}
				{list?.length === 0 && (
					<p className="p-2 text-sm text-muted-foreground">{t('groups.empty')}</p>
				)}
				{list
					?.filter((g) => !g.parent)
					.flatMap((g) => [g, ...list.filter((child) => child.parent === g.id)])
					.map((g) => (
						<Link
							className={cn(
								'mb-1 block rounded-xl p-3 text-sm hover:bg-muted',
								g.parent && 'ml-4 border-l py-2',
								g.id === rid && 'bg-muted',
							)}
							key={g.id}
							to={'/groups/' + g.id}
						>
							<div className="mb-2 flex items-center justify-between gap-2">
								<strong className="truncate font-medium">
									{g.parent ? '# ' : ''}
									{g.name || t('groups.untitled')}
								</strong>
								{g.unread && (
									<span
										className="size-2 shrink-0 rounded-full bg-primary"
										aria-label={t('groups.unread')}
									/>
								)}
							</div>
							<div className="flex items-center gap-2 text-xs text-muted-foreground">
								<div className="flex -space-x-1">
									{g.members.slice(0, 3).map((m) => (
										<BotAvatar key={m.id} agent={m.agent_id} name={m.name} />
									))}
								</div>
								{g.archived ? t('groups.archived') : t('groups.' + g.mode)}
							</div>
						</Link>
					))}
				<PendingGroups />
				<PendingGroups deliveries />
			</aside>
			{rid ? (
				<Timeline key={rid} rid={rid} edit={setDialog} writable={mode === 'on'} />
			) : (
				<div className="hidden flex-1 flex-col items-center justify-center gap-4 md:flex">
					<MessagesSquare size={40} strokeWidth={1.3} />
					<h2 className="text-xl">{t('groups.start')}</h2>
					{mode === 'on' && (
						<Button variant="outline" onClick={() => setDialog('new')}>
							<Plus />
							{t('groups.create')}
						</Button>
					)}
				</div>
			)}
			{dialog && (
				<EditGroup
					group={dialog === 'new' ? undefined : dialog}
					close={() => setDialog(null)}
				/>
			)}
		</div>
	);
}
