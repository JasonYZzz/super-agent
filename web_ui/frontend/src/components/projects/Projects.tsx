import { useMutation, useQueryClient } from '@tanstack/react-query';
import {
	Archive,
	ArchiveRestore,
	Check,
	ChevronDown,
	ChevronRight,
	Ellipsis,
	Folder,
	FolderOpen,
	FolderPlus,
	Pencil,
	Trash2,
	Settings2,
	SquarePen,
} from 'lucide-react';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';

import { ProjectForm } from './ProjectForm';
import { sessionApi, type AgentView } from '@/api';
import { client } from '@/api/client';
import { DeleteDialog } from '@/components/dialog/DeleteDialog';
import { RenameSessionDialog } from '@/components/dialog/RenameSessionDialog';
import { AgentSelect } from '@/components/select/AgentSelect';
import { Button } from '@/components/ui/button';
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogHeader,
	DialogTitle,
	DialogFooter,
} from '@/components/ui/dialog';
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuTrigger,
	DropdownMenuItem,
	DropdownMenuLabel,
	DropdownMenuSeparator,
} from '@/components/ui/dropdown-menu';
import { useSidebar } from '@/components/ui/sidebar';
import { useProjects, type Thread, type Project } from '@/hooks/useProjects';
import { useTranslation } from '@/i18n/useI18n';
import { cn } from '@/lib/utils';

type Scope = { agent: string | null; session: string | null };

export function ProjectSwitcher({ agent, session }: Scope) {
	const { t } = useTranslation();
	const { current, projects, move, enabled } = useProjects(session);
	const [creating, setCreating] = useState(false);
	const assign = useMutation({ mutationFn: (id: string | null) => move(agent!, session!, id) });
	if (!enabled || !agent || !session) return null;
	return (
		<>
			<DropdownMenu>
				<DropdownMenuTrigger asChild>
					<Button
						variant="ghost"
						size="sm"
						disabled={assign.isPending}
						title={current?.root ?? t('projects.move')}
						aria-label={t('projects.move')}
						className="min-w-0 shrink max-w-48 overflow-hidden px-1 @max-xs:gap-1"
					>
						<FolderOpen />
						<span className="truncate">{current?.name ?? t('projects.free')}</span>
						<ChevronDown className="size-3 text-muted-foreground @max-xs:hidden" />
					</Button>
				</DropdownMenuTrigger>
				<DropdownMenuContent align="start" className="max-h-80 w-60 overflow-auto">
					<DropdownMenuLabel>{t('projects.move')}</DropdownMenuLabel>
					<DropdownMenuItem onSelect={() => assign.mutate(null)}>
						<SquarePen />
						{t('projects.free')}
						{!current && <Check className="ml-auto" />}
					</DropdownMenuItem>
					{projects
						.filter((p) => !p.archived)
						.map((p) => (
							<DropdownMenuItem key={p.id} onSelect={() => assign.mutate(p.id)}>
								<Folder />
								<span className="truncate">{p.name}</span>
								{current?.id === p.id && <Check className="ml-auto" />}
							</DropdownMenuItem>
						))}
					<DropdownMenuSeparator />
					<DropdownMenuItem onSelect={() => setCreating(true)}>
						<FolderPlus />
						{t('projects.fromChat')}
					</DropdownMenuItem>
				</DropdownMenuContent>
			</DropdownMenu>
			{creating && (
				<ProjectForm
					agent={agent}
					session={session}
					onClose={() => setCreating(false)}
					attach
				/>
			)}
		</>
	);
}

export function ProjectTree({ agent, session, agents }: Scope & { agents: AgentView[] }) {
	const { projects, enabled, query, refresh, move } = useProjects(session);
	const { t } = useTranslation();
	const cache = useQueryClient();
	const navigate = useNavigate();
	const { setOpenMobile } = useSidebar();
	const [renaming, setRenaming] = useState<Thread>();
	const [deleting, setDeleting] = useState<Thread>();
	async function reload(aid: string) {
		await Promise.all([cache.invalidateQueries({ queryKey: ['sessions', aid] }), refresh()]);
	}
	const [editing, setEditing] = useState<Project | 'new'>();
	const [expanded, setExpanded] = useState<Record<string, boolean>>({});
	const [starting, setStarting] = useState('');
	const [choice, setChoice] = useState('');
	const [archive, setArchive] = useState(false);
	const start = (id: string) => {
		setStarting(id);
		setChoice(agent ?? agents[0]?.id ?? '');
	};
	const open = (aid: string, id: string) => {
		setOpenMobile(false);
		navigate('/chat/' + aid + '/' + id);
	};
	const add = useMutation({
		mutationFn: async () => {
			const seed = (await sessionApi.list(choice)).sessions[0]?.session.config;
			const { session_id } = await sessionApi.create({
				agent_id: choice,
				...(seed?.chat_model_config ? { chat_model_config: seed.chat_model_config } : {}),
			});
			await move(choice, session_id, starting);
			await cache.invalidateQueries({ queryKey: ['sessions', choice] });
			setExpanded((o) => ({ ...o, [starting]: true }));
			setStarting('');
			open(choice, session_id);
		},
	});
	const toggle = useMutation({
		mutationFn: async (p: Project) => {
			await client.patch('/projects/' + p.id, { archived: !p.archived });
			await refresh();
		},
	});
	if (!enabled) return null;
	const archived = projects.filter((p) => p.archived);
	return (
		<section className="px-2 pt-2 pb-3">
			<div className="flex h-9 items-center justify-between pl-2 text-xs text-muted-foreground">
				{t('projects.title')}
				<Button
					variant="ghost"
					size="icon-sm"
					aria-label={t('projects.create')}
					tooltip={t('projects.create')}
					onClick={() => setEditing('new')}
				>
					<FolderPlus />
				</Button>
			</div>
			{query.isError && (
				<Button variant="ghost" size="sm" onClick={() => void query.refetch()}>
					{t('projects.retry')}
				</Button>
			)}
			{!query.isPending && !query.isError && !projects.length && (
				<Button
					variant="ghost"
					className="w-full justify-start font-normal"
					onClick={() => setEditing('new')}
				>
					<Folder />
					{t('projects.open')}
				</Button>
			)}
			{projects
				.filter((p) => !p.archived || archive || p.sessions.some((s) => s.id === session))
				.map((p) => {
					const selected = p.sessions.some((s) => s.id === session);
					const shown = expanded[p.id] ?? (selected || p.id === projects[0]?.id);
					return (
						<div key={p.id}>
							<div className="group/folder flex items-center rounded-lg hover:bg-sidebar-accent">
								<button
									className="flex h-9 min-w-0 flex-1 items-center gap-2 px-1 text-sm font-medium"
									title={p.root ?? p.name}
									aria-expanded={shown}
									onClick={() => setExpanded((o) => ({ ...o, [p.id]: !shown }))}
								>
									{shown ? (
										<ChevronDown className="size-3 shrink-0" />
									) : (
										<ChevronRight className="size-3 shrink-0" />
									)}
									{p.archived ? (
										<Archive className="size-4 shrink-0" />
									) : (
										<Folder className="size-4 shrink-0 text-muted-foreground" />
									)}
									<span className="truncate">{p.name}</span>
								</button>
								<DropdownMenu>
									<DropdownMenuTrigger asChild>
										<Button
											variant="ghost"
											size="icon-xs"
											aria-label={t('projects.settings')}
											className="md:sr-only md:group-hover/folder:not-sr-only md:focus-visible:not-sr-only md:aria-expanded:not-sr-only"
										>
											<Ellipsis />
										</Button>
									</DropdownMenuTrigger>
									<DropdownMenuContent align="start">
										<DropdownMenuItem onSelect={() => setEditing(p)}>
											<Settings2 />
											{t('projects.settings')}
										</DropdownMenuItem>
										<DropdownMenuItem onSelect={() => toggle.mutate(p)}>
											{p.archived ? <ArchiveRestore /> : <Archive />}
											{t(
												p.archived
													? 'projects.restore'
													: 'projects.archive',
											)}
										</DropdownMenuItem>
									</DropdownMenuContent>
								</DropdownMenu>
								{!p.archived && (
									<Button
										variant="ghost"
										size="icon-sm"
										aria-label={t('projects.newChat')}
										tooltip={t('projects.newChat')}
										onClick={() => start(p.id)}
									>
										<SquarePen />
									</Button>
								)}
							</div>
							{shown &&
								p.sessions.map((s) => (
									<div key={s.id} className="group/thread relative">
										<button
											onClick={() => open(s.agent_id, s.id)}
											title={s.title ?? s.agent}
											aria-current={s.id === session ? 'page' : undefined}
											className={cn(
												'grid min-h-10 w-full gap-0.5 rounded-lg py-1.5 pr-7 pl-7 text-left text-sm hover:bg-sidebar-accent',
												s.id === session && 'bg-sidebar-accent font-medium',
											)}
										>
											<span className="min-w-0 flex-1 truncate">
												{s.title &&
												!/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?$/.test(
													s.title,
												)
													? s.title
													: t('chat.session.unnamed')}
											</span>
											<span className="truncate text-xs text-muted-foreground">
												{s.agent}
											</span>
										</button>
										<DropdownMenu>
											<DropdownMenuTrigger asChild>
												<Button
													size="icon-xs"
													variant="ghost"
													aria-label={t('session-menu.actions')}
													className="absolute right-1 top-1/2 -translate-y-1/2 md:opacity-0 group-hover/thread:opacity-100 focus-visible:opacity-100 aria-expanded:opacity-100"
												>
													<Ellipsis />
												</Button>
											</DropdownMenuTrigger>
											<DropdownMenuContent>
												<DropdownMenuItem onSelect={() => setRenaming(s)}>
													<Pencil />
													{t('session-menu.rename')}
												</DropdownMenuItem>
												<DropdownMenuItem
													onSelect={() => move(s.agent_id, s.id, null)}
												>
													<SquarePen />
													{t('projects.detach')}
												</DropdownMenuItem>
												<DropdownMenuSeparator />
												<DropdownMenuItem
													variant="destructive"
													onSelect={() => setDeleting(s)}
												>
													<Trash2 />
													{t('session-menu.delete')}
												</DropdownMenuItem>
											</DropdownMenuContent>
										</DropdownMenu>
									</div>
								))}
							{shown && !p.sessions.length && !p.archived && (
								<button
									className="min-h-9 w-full pl-7 text-left text-sm text-muted-foreground hover:text-foreground"
									onClick={() => start(p.id)}
								>
									{t('projects.newChat')}
								</button>
							)}
						</div>
					);
				})}
			{!!archived.length && (
				<Button
					size="sm"
					variant="ghost"
					className="mt-1 text-muted-foreground"
					aria-expanded={archive}
					onClick={() => setArchive(!archive)}
				>
					<Archive />
					{t('projects.archived')} ({archived.length})
				</Button>
			)}
			<RenameSessionDialog
				open={!!renaming}
				currentName={renaming?.title ?? ''}
				onOpenChange={(v) => {
					if (!v) setRenaming(undefined);
				}}
				onConfirm={async (name) => {
					if (!renaming) return;
					await sessionApi.update(renaming.id, renaming.agent_id, { name });
					await reload(renaming.agent_id);
				}}
			/>
			<DeleteDialog
				open={!!deleting}
				onOpenChange={(v) => {
					if (!v) setDeleting(undefined);
				}}
				title={t('common.deleteTitle', {
					entity: t('dialog-session-delete.entity'),
					name: deleting?.title ?? '',
				})}
				description={t('common.deleteDescription')}
				confirmLabel={t('dialog-session-delete.confirm')}
				onConfirm={async () => {
					if (!deleting) return;
					await sessionApi.delete(deleting.id, deleting.agent_id);
					if (deleting.id === session)
						navigate('/chat/' + deleting.agent_id, { replace: true });
					await reload(deleting.agent_id);
				}}
			/>
			{editing && (
				<ProjectForm
					edit={editing === 'new' ? undefined : editing}
					agent={agent}
					session={session}
					onClose={() => setEditing(undefined)}
					afterCreate={start}
				/>
			)}
			<Dialog
				open={!!starting}
				onOpenChange={(v) => {
					if (!v && !add.isPending) setStarting('');
				}}
			>
				<DialogContent className="shadow-none!">
					<DialogHeader>
						<DialogTitle>{t('projects.newChat')}</DialogTitle>
						<DialogDescription>
							{projects.find((p) => p.id === starting)?.name}
						</DialogDescription>
					</DialogHeader>
					<AgentSelect agents={agents} value={choice} onChange={setChoice} />
					<DialogFooter>
						<Button variant="ghost" onClick={() => setStarting('')}>
							{t('common.cancel')}
						</Button>
						<Button disabled={!choice || add.isPending} onClick={() => add.mutate()}>
							{t('chat.newSession')}
						</Button>
					</DialogFooter>
				</DialogContent>
			</Dialog>
		</section>
	);
}
