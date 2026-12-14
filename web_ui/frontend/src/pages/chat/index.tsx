import { useQuery } from '@tanstack/react-query';
import { format, isToday } from 'date-fns';
import {
	BotMessageSquare,
	Cable,
	CalendarClock,
	Ellipsis,
	type LucideIcon,
	MessageSquareDashed,
	Pencil,
	Plus,
	Settings2,
	Trash2,
	Users,
} from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';

import { ChatViewport } from './ChatViewport';
import { sessionApi } from '@/api';
import type { SessionRecord, SessionSourceKind } from '@/api';
import { runApi, assistantScope } from '@/api/runs';
import { RunInbox } from '@/components/chat/RunInbox';
import { AgentDialog } from '@/components/dialog/AgentDialog';
import { DeleteDialog } from '@/components/dialog/DeleteDialog';
import { EditAgentDialog } from '@/components/dialog/EditAgentDialog';
import { RenameSessionDialog } from '@/components/dialog/RenameSessionDialog';
import { ConversationSearch } from '@/components/layout/ConversationSearch';
import { ProjectTree } from '@/components/projects/Projects';
import { AgentSelect } from '@/components/select/AgentSelect';
import { ChatTourController } from '@/components/tour/ChatTourController';
import { Button } from '@/components/ui/button';
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import {
	Empty,
	EmptyHeader,
	EmptyTitle,
	EmptyDescription,
	EmptyMedia,
} from '@/components/ui/empty';
import {
	Sidebar,
	SidebarContent,
	SidebarGroup,
	SidebarGroupContent,
	SidebarGroupLabel,
	SidebarMenu,
	SidebarMenuAction,
	SidebarMenuBadge,
	SidebarMenuButton,
	SidebarMenuItem,
	SidebarProvider,
	useSidebar,
} from '@/components/ui/sidebar';
import { AudioProvider } from '@/context/AudioContext';
import { useAgents } from '@/hooks/useAgents';
import { useHarnessCapabilities } from '@/hooks/useHarnessCapabilities';
import { useProjects } from '@/hooks/useProjects';
import { useSessions } from '@/hooks/useSessions';
import { useTranslation } from '@/i18n/useI18n.ts';
import { clearClientExternalToolSelection } from '@/lib/client-external-tool-store';
import { recordDate } from '@/lib/record-date';
import { Invite } from '@/pages/groups/Invite';

/**
 * The chat page's outer shell. Responsibilities split cleanly:
 *
 * - **This component** owns *which* `(agent, session)` is being
 *   viewed. The URL is the single source of truth: every selection
 *   (agent dropdown, session row, team member, new session) is a
 *   ``navigate(...)`` call. State is derived from ``useParams``,
 *   never duplicated in React state. Renders the main left sidebar
 *   (agent picker + session list + create/rename/delete actions) and
 *   computes the ``effective`` ids to feed the chat viewport.
 * - **`ChatViewport`** owns *what* to render for that pair: messages,
 *   model selector, permission mode, workspace drawer, team sidebar.
 *
 * Splitting along this seam means switching between the leader's
 * session and a focused team member is just a prop change for the
 * viewport — the leader's session list stays anchored in this outer
 * sidebar. Driving everything off URL also gets us browser back /
 * forward, shareable links, and refresh-preserving state for free.
 *
 * @returns The chat page JSX.
 */
// Icon per session origin, shown only when a sidebar mixes sources.
const SOURCE_ICON: Record<SessionSourceKind, LucideIcon> = {
	user: BotMessageSquare,
	schedule: CalendarClock,
	channel: Cable,
	team: Users,
};

/** localStorage keys holding the last (agent, session) the user viewed. */
const LAST_AGENT_KEY = 'chat_last_agent';
const LAST_SESSION_KEY = 'chat_last_session';

// Auto-naming falls back to the creation timestamp; a raw date in the sidebar
// reads as machine output, so give it the same courtesy as the top bar.
const TIMESTAMP_NAME = /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?$/;

const ChatPageInner = () => {
	const capabilities = useHarnessCapabilities();
	const navigate = useNavigate();
	const {
		agentId: urlAgentId,
		sessionId: urlSessionId,
		memberId: urlMemberId,
	} = useParams<{
		agentId?: string;
		sessionId?: string;
		memberId?: string;
	}>();
	const { t } = useTranslation();
	const { agents, refetch: refetchAgents, remove: removeAgent } = useAgents();
	const assistant = useQuery({
		queryKey: ['core-assistant', ...assistantScope()],
		enabled: !!capabilities.data?.assistant_chat,
		queryFn: async () => {
			const home = await runApi.assistant();
			await refetchAgents();
			return home;
		},
		staleTime: Infinity,
	});

	const {
		sessions,
		loading: sessionsLoading,
		refetch: refetchSessions,
		create: createSession,
		update: updateSession,
		remove: removeSession,
	} = useSessions(urlAgentId ?? null);

	const { isMobile, setOpen, setOpenMobile } = useSidebar();
	const [editOpen, setEditOpen] = useState(false);
	const [deleteOpen, setDeleteOpen] = useState(false);
	const [renameOpen, setRenameOpen] = useState(false);
	const [renameSession, setRenameSession] = useState<SessionRecord | null>(null);
	const [deleteSessionOpen, setDeleteSessionOpen] = useState(false);
	const [sessionToDelete, setSessionToDelete] = useState<SessionRecord | null>(null);

	const projectState = useProjects(urlSessionId);
	const linked = new Set(projectState.projects.flatMap((p) => p.sessions.map((s) => s.id)));
	const standalone = sessions.filter((v) => !linked.has(v.session.id));
	const selectedAgent = agents.find((a) => a.id === urlAgentId) ?? null;
	const personalAgent = agents.find((a) => a.id === assistant.data?.agent_id);
	const currentView = sessions.find((v) => v.session.id === urlSessionId) ?? null;
	// Show a per-origin icon only when sessions actually mix sources —
	// a uniform list needs no disambiguation.
	const showSourceIcons = new Set(sessions.map((v) => v.session.origin.type)).size > 1;

	// "Inner focus" — when the URL carries a third `:memberId` segment
	// the user is drilling into a team member's chat. The main sidebar
	// stays anchored on the outer (leader) session; only the chat
	// viewport follows this inner focus. When `urlMemberId` is
	// undefined or doesn't resolve to a known team member, the inner
	// focus collapses back to the outer (leader) session.
	const focusedMember = urlMemberId
		? (currentView?.team?.members.find((m) => m.agent.id === urlMemberId) ?? null)
		: null;
	const effectiveAgentId =
		focusedMember && focusedMember.session_id ? focusedMember.agent.id : (urlAgentId ?? null);
	const effectiveSessionId =
		focusedMember && focusedMember.session_id
			? focusedMember.session_id
			: currentView
				? (urlSessionId ?? null)
				: null;

	// Remember where the user was, so coming back to a bare `/chat` —
	// from another page, or from a new tab — reopens it instead of
	// making them pick the same pair again.
	useEffect(() => {
		if (!urlAgentId || !urlSessionId) return;
		localStorage.setItem(LAST_AGENT_KEY, urlAgentId);
		localStorage.setItem(LAST_SESSION_KEY, urlSessionId);
	}, [urlAgentId, urlSessionId]);

	// Redirect: URL is missing an agent → reopen the last one viewed,
	// falling back to the first, and rewrite the URL in-place (replace
	// so we don't pollute history).
	useEffect(() => {
		if (
			urlAgentId ||
			!agents.length ||
			capabilities.isPending ||
			(capabilities.data?.assistant_chat && !assistant.data)
		)
			return;
		const remembered = localStorage.getItem(LAST_AGENT_KEY);
		const agent =
			agents.find((a) => a.id === remembered) ??
			agents.find((a) => a.id === assistant.data?.agent_id) ??
			agents[0];
		navigate(`/chat/${agent.id}`, { replace: true });
	}, [agents, urlAgentId, navigate, capabilities.isPending, capabilities.data, assistant.data]);

	// Redirect: URL has an agent but no session, or its sessionId no
	// longer exists for this agent → reopen the last session viewed
	// under *this* agent, falling back to the first available one.
	useEffect(() => {
		if (!urlAgentId || !sessions.length || sessions.some((v) => v.session.id === urlSessionId))
			return;
		let current = true;
		const fallback = (views: typeof sessions) => {
			if (!current || !views.length || views.some((v) => v.session.id === urlSessionId))
				return;
			const remembered =
				localStorage.getItem(LAST_AGENT_KEY) === urlAgentId
					? localStorage.getItem(LAST_SESSION_KEY)
					: null;
			const view = views.find((v) => v.session.id === remembered) ?? views[0];
			navigate(`/chat/${urlAgentId}/${view.session.id}`, { replace: true });
		};
		// A workbench launch can create the session before the cached list refreshes.
		if (urlSessionId) void refetchSessions().then(fallback);
		else fallback(sessions);
		return () => {
			current = false;
		};
	}, [urlAgentId, urlSessionId, sessions, navigate, refetchSessions]);

	// The click lock covers both the empty-history check and the creation request.
	// An unnamed durable run may have no native messages, so check both histories.
	const creationLock = useRef(false);
	const [creating, setCreating] = useState(false);
	const handleCreateSession = async () => {
		if (!urlAgentId || creationLock.current) return;
		creationLock.current = true;
		setCreating(true);
		const route = location.pathname;
		const openDraft = async () => {
			if (location.pathname !== route) return;
			// A second tab may have created an empty draft while this tab waited.
			const latest = (await sessionApi.list(urlAgentId)).sessions;
			const membership = projectState.enabled
				? (await projectState.query.refetch({ throwOnError: true })).data
				: [];
			const drafts = latest.filter(
				(view) =>
					view &&
					!membership?.some((p) => p.sessions.some((s) => s.id === view.session.id)) &&
					view.status === 'idle' &&
					view.session.origin.type === 'user' &&
					!view.team &&
					(!view.session.config.name || TIMESTAMP_NAME.test(view.session.config.name)),
			);
			// Try the latest draft as well when the active conversation still has a placeholder name.
			const candidates = new Set([
				drafts.find((v) => v.session.id === urlSessionId),
				drafts[0],
			]);
			for (const candidate of candidates) {
				if (!candidate) continue;
				const id = candidate.session.id;
				const [history, runs] = await Promise.all([
					sessionApi.messages(id, urlAgentId, { limit: 1 }),
					capabilities.data?.assistant_chat ? runApi.list(id) : Promise.resolve([]),
				]);
				if (location.pathname !== route) return;
				if (!history.messages.length && !history.is_running && !runs.length) {
					navigate(`/chat/${urlAgentId}/${id}`);
					setOpenMobile(false);
					return;
				}
			}
			const seedConfig = currentView?.session.config ?? latest[0]?.session.config;
			const res = await createSession({
				agent_id: urlAgentId,
				...(seedConfig?.chat_model_config
					? { chat_model_config: seedConfig.chat_model_config }
					: {}),
				...(seedConfig?.fallback_chat_model_config
					? { fallback_chat_model_config: seedConfig.fallback_chat_model_config }
					: {}),
				...(seedConfig?.realtime_model_config
					? { realtime_model_config: seedConfig.realtime_model_config }
					: {}),
			});
			if (location.pathname === route) {
				navigate(`/chat/${urlAgentId}/${res.session_id}`);
				setOpenMobile(false);
			}
		};
		try {
			if (navigator.locks) {
				const key = JSON.stringify(['new-chat', ...assistantScope(), urlAgentId]);
				await navigator.locks.request(key, openDraft);
			} else await openDraft();
		} catch {
			// The API client displays the failure and the same action can be retried.
		} finally {
			creationLock.current = false;
			setCreating(false);
		}
	};

	const handleAgentDeleted = async () => {
		navigate('/chat', { replace: true });
		await refetchAgents();
	};

	const handleDeleteSession = async (sessionId: string) => {
		await removeSession(sessionId);
		if (projectState.enabled) await projectState.refresh();
		if (urlAgentId) clearClientExternalToolSelection(urlAgentId, sessionId);
		// If we just removed the session the URL is pointing at, fall
		// back to the parent /chat/:agentId path; the redirect effect
		// will then pick the next available session.
		if (sessionId === urlSessionId && urlAgentId) {
			navigate(`/chat/${urlAgentId}`, { replace: true });
		}
	};

	const requestDeleteSession = (session: SessionRecord) => {
		setSessionToDelete(session);
		setDeleteSessionOpen(true);
	};

	const handleRenameConfirm = async (name: string) => {
		if (!renameSession) return;
		await updateSession(renameSession.id, { name });
		if (projectState.enabled) await projectState.refresh();
	};

	const todaySessions = standalone.filter((sess) => isToday(recordDate(sess.session.created_at)));
	const earlierSessions = standalone.filter(
		(sess) => !isToday(recordDate(sess.session.created_at)),
	);

	return (
		<div className="flex h-full min-h-0 w-full">
			{/*
			 * Desktop stays `collapsible="none"` so the session list sits in
			 * normal flow beside the app rail (AppSidebar). Mobile switches to
			 * `offcanvas`, which makes shadcn's Sidebar render its Sheet overlay
			 * (the drawer we want) — instead of the desktop `fixed left-0`
			 * container, which would otherwise cover the app rail.
			 */}
			<Sidebar
				collapsible={isMobile ? 'offcanvas' : 'none'}
				className="chat-sessions border-r border-sidebar-border"
			>
				{/* Scrolling moves down to the session list below, so the
				    agent picker and the new-session button stay put. */}
				<SidebarContent className="my-0 overflow-hidden">
					<SidebarGroup className="px-2 py-0">
						<SidebarGroupLabel className="min-h-11 justify-between">
							{t('desk.assistants')}
							<div className="flex items-center">
								{!isMobile && <ConversationSearch inChat />}
								<AgentDialog onCreated={refetchAgents}>
									<Button
										variant="ghost"
										size="icon-xs"
										title={t('dialog-agent-create.title')}
									>
										<Plus id="tour-create-agent" className="size-3.5" />
									</Button>
								</AgentDialog>
							</div>
						</SidebarGroupLabel>
						<SidebarGroupContent className="flex items-center">
							<AgentSelect
								className="flex-1 min-w-0"
								agents={agents}
								value={urlAgentId ?? null}
								onChange={(id) => navigate(`/chat/${id}`)}
								variant="ghost"
								size="default"
							/>
							<DropdownMenu>
								<DropdownMenuTrigger asChild>
									<Button
										className="shrink-0 text-muted-foreground"
										variant="ghost"
										size="icon"
										disabled={!urlAgentId || !selectedAgent?.editable}
									>
										<Ellipsis />
									</Button>
								</DropdownMenuTrigger>
								{/* w-auto: the default pins the menu to the
								    trigger's width, which is a 32px icon button. */}
								<DropdownMenuContent className="w-auto">
									<DropdownMenuItem onClick={() => setEditOpen(true)}>
										<Settings2 />
										{t('agent-menu.settings')}
									</DropdownMenuItem>
									<DropdownMenuItem
										onClick={() => setDeleteOpen(true)}
										variant="destructive"
									>
										<Trash2 />
										{t('agent-menu.delete')}
									</DropdownMenuItem>
								</DropdownMenuContent>
							</DropdownMenu>
						</SidebarGroupContent>
					</SidebarGroup>
					<SidebarGroup className="mt-1 min-h-0 flex-1 px-2 py-0">
						<SidebarGroupContent className="flex min-h-0 flex-1 flex-col">
							<SidebarGroup>
								<SidebarMenu className="mb-2">
									{/* Outlined rather than a solid orange block: a full-width
									    fill made the lowest-value action in the rail the most
									    saturated thing on screen, out-shouting the actual primary
									    CTA (send). Orange now marks intent, not weight. */}
									<Button
										id="tour-create-session"
										variant="outline"
										className="justify-start border-border/80 bg-card px-3 font-medium hover:bg-sidebar-accent"
										disabled={
											!urlAgentId ||
											sessionsLoading ||
											creating ||
											capabilities.isPending
										}
										aria-busy={creating}
										onClick={handleCreateSession}
									>
										<Plus />
										{t('chat.newSession')}
									</Button>
								</SidebarMenu>
							</SidebarGroup>

							<div className="no-scrollbar min-h-0 flex-1 overflow-y-auto">
								<ProjectTree
									agent={urlAgentId ?? null}
									session={urlSessionId ?? null}
									agents={agents}
								/>
								<SidebarGroupLabel className="justify-between">
									{projectState.enabled
										? t('projects.free')
										: t('chat.session.label')}
									<span className="text-[10px] text-text-data font-mono">
										{standalone.length}
									</span>
								</SidebarGroupLabel>
								{standalone.length === 0 ? (
									projectState.enabled ? null : (
										<Empty className="border-none py-4 min-h-50">
											<EmptyHeader>
												<EmptyMedia variant="icon">
													<MessageSquareDashed />
												</EmptyMedia>
												<EmptyTitle>
													{t('chat.session.emptyTitle')}
												</EmptyTitle>
												<EmptyDescription>
													{urlAgentId
														? t('chat.session.emptyHasAgent')
														: t('chat.session.emptyNoAgent')}
												</EmptyDescription>
											</EmptyHeader>
										</Empty>
									)
								) : (
									<>
										{todaySessions.length > 0 && (
											<SidebarGroup>
												<SidebarGroupLabel>
													{t('chat.session.today')}
												</SidebarGroupLabel>
												<SidebarGroupContent>
													<SidebarMenu>
														{todaySessions.map((view) => {
															const session = view.session;
															const SourceIcon =
																SOURCE_ICON[session.origin.type] ??
																BotMessageSquare;
															return (
																<SidebarMenuItem key={session.id}>
																	{/* Wider right gutter than the stock
															    pr-8: the badge holds a mono timestamp. */}
																	<SidebarMenuButton
																		className="text-muted-foreground hover:text-foreground group-has-data-[sidebar=menu-action]/menu-item:pr-16"
																		isActive={
																			urlSessionId ===
																			session.id
																		}
																		onClick={() => {
																			navigate(
																				`/chat/${urlAgentId}/${session.id}`,
																			);
																			setOpenMobile(false);
																		}}
																	>
																		{showSourceIcons && (
																			<SourceIcon />
																		)}
																		<span className="truncate">
																			{TIMESTAMP_NAME.test(
																				session.config
																					.name ?? '',
																			)
																				? t(
																						'chat.session.unnamed',
																					)
																				: session.config
																						.name ||
																					session.id}
																		</span>
																	</SidebarMenuButton>
																	{/* Badge and action are mutually exclusive.
															    Keyboard focus reveals the action, plain
															    focus-within does not — otherwise clicking
															    the row would pin it open. */}
																	<SidebarMenuBadge className="max-md:hidden group-hover/menu-item:hidden group-has-focus-visible/menu-item:hidden group-has-data-[state=open]/menu-item:hidden text-text-tertiary! font-mono">
																		{format(
																			recordDate(
																				view.session
																					.created_at,
																			),
																			'HH:mm',
																		)}
																	</SidebarMenuBadge>
																	<DropdownMenu>
																		<DropdownMenuTrigger
																			asChild
																		>
																			<SidebarMenuAction
																				aria-label={t(
																					'session-menu.actions',
																				)}
																				className="md:opacity-0 group-hover/menu-item:opacity-100 group-has-focus-visible/menu-item:opacity-100 aria-expanded:opacity-100 peer-data-active/menu-button:text-sidebar-accent-foreground"
																			>
																				<Ellipsis />
																			</SidebarMenuAction>
																		</DropdownMenuTrigger>
																		<DropdownMenuContent
																			className="w-auto"
																			side="right"
																			align="start"
																		>
																			<DropdownMenuItem
																				onClick={() => {
																					setRenameSession(
																						session,
																					);
																					setRenameOpen(
																						true,
																					);
																				}}
																			>
																				<Pencil />
																				{t(
																					'session-menu.rename',
																				)}
																			</DropdownMenuItem>
																			<DropdownMenuItem
																				variant="destructive"
																				onClick={() =>
																					requestDeleteSession(
																						session,
																					)
																				}
																			>
																				<Trash2 />
																				{t(
																					'session-menu.delete',
																				)}
																			</DropdownMenuItem>
																		</DropdownMenuContent>
																	</DropdownMenu>
																</SidebarMenuItem>
															);
														})}
													</SidebarMenu>
												</SidebarGroupContent>
											</SidebarGroup>
										)}
										{earlierSessions.length > 0 && (
											<SidebarGroup>
												<SidebarGroupLabel>
													{t('chat.session.earlier')}
												</SidebarGroupLabel>
												<SidebarGroupContent>
													<SidebarMenu>
														{earlierSessions.map((view) => {
															const session = view.session;
															const SourceIcon =
																SOURCE_ICON[session.origin.type] ??
																BotMessageSquare;
															return (
																<SidebarMenuItem key={session.id}>
																	<SidebarMenuButton
																		className="text-muted-foreground hover:text-foreground group-has-data-[sidebar=menu-action]/menu-item:pr-16"
																		isActive={
																			urlSessionId ===
																			session.id
																		}
																		onClick={() => {
																			navigate(
																				`/chat/${urlAgentId}/${session.id}`,
																			);
																			setOpenMobile(false);
																		}}
																	>
																		{showSourceIcons && (
																			<SourceIcon />
																		)}
																		<span className="truncate">
																			{TIMESTAMP_NAME.test(
																				session.config
																					.name ?? '',
																			)
																				? t(
																						'chat.session.unnamed',
																					)
																				: session.config
																						.name ||
																					session.id}
																		</span>
																	</SidebarMenuButton>
																	<SidebarMenuBadge className="max-md:hidden group-hover/menu-item:hidden group-has-focus-visible/menu-item:hidden group-has-data-[state=open]/menu-item:hidden text-text-tertiary! font-mono">
																		{format(
																			recordDate(
																				view.session
																					.created_at,
																			),
																			'MMM dd',
																		)}
																	</SidebarMenuBadge>
																	<DropdownMenu>
																		<DropdownMenuTrigger
																			asChild
																		>
																			<SidebarMenuAction
																				aria-label={t(
																					'session-menu.actions',
																				)}
																				className="md:opacity-0 group-hover/menu-item:opacity-100 group-has-focus-visible/menu-item:opacity-100 aria-expanded:opacity-100 peer-data-active/menu-button:text-sidebar-accent-foreground"
																			>
																				<Ellipsis />
																			</SidebarMenuAction>
																		</DropdownMenuTrigger>
																		<DropdownMenuContent
																			className="w-auto"
																			side="right"
																			align="start"
																		>
																			<DropdownMenuItem
																				onClick={() => {
																					setRenameSession(
																						session,
																					);
																					setRenameOpen(
																						true,
																					);
																				}}
																			>
																				<Pencil />
																				{t(
																					'session-menu.rename',
																				)}
																			</DropdownMenuItem>
																			<DropdownMenuItem
																				variant="destructive"
																				onClick={() =>
																					requestDeleteSession(
																						session,
																					)
																				}
																			>
																				<Trash2 />
																				{t(
																					'session-menu.delete',
																				)}
																			</DropdownMenuItem>
																		</DropdownMenuContent>
																	</DropdownMenu>
																</SidebarMenuItem>
															);
														})}
													</SidebarMenu>
												</SidebarGroupContent>
											</SidebarGroup>
										)}
									</>
								)}
							</div>
						</SidebarGroupContent>
					</SidebarGroup>
				</SidebarContent>
			</Sidebar>
			<div className="flex flex-1 flex-col min-w-0">
				{assistant.isError && (
					<p role="alert">
						通用助手连接失败。
						<button type="button" onClick={() => void assistant.refetch()}>
							重新连接
						</button>
					</p>
				)}
				{effectiveSessionId && effectiveAgentId && !currentView?.team && (
					<Invite
						key={'invite-' + effectiveSessionId}
						agent={effectiveAgentId}
						session={effectiveSessionId}
						agents={agents}
					/>
				)}
				<ChatViewport
					key={effectiveSessionId ?? effectiveAgentId}
					agentId={effectiveAgentId}
					sessionId={effectiveSessionId}
					assistant={
						!!effectiveAgentId &&
						!focusedMember &&
						(!currentView?.team ||
							currentView.team.team.session_id === effectiveSessionId) &&
						(effectiveAgentId === assistant.data?.agent_id ||
							(!!capabilities.data?.role_delegation &&
								!!personalAgent &&
								selectedAgent?.user_id === personalAgent.user_id))
					}
					assistantLoading={
						capabilities.isPending ||
						(!!capabilities.data?.assistant_chat &&
							(!assistant.data || !personalAgent || !selectedAgent))
					}
					onSessionsChanged={refetchSessions}
					inbox={<RunInbox sessionId={effectiveSessionId} agents={agents} />}
				/>
			</div>
			{selectedAgent && (
				<>
					<EditAgentDialog
						open={editOpen}
						onOpenChange={setEditOpen}
						agent={selectedAgent}
						onUpdated={refetchAgents}
					/>
					<DeleteDialog
						open={deleteOpen}
						onOpenChange={setDeleteOpen}
						title={t('common.deleteTitle', {
							entity: t('dialog-agent-delete.entity'),
							name: selectedAgent.data.name,
						})}
						description={t('common.deleteDescription')}
						confirmLabel={t('dialog-agent-delete.confirm')}
						onConfirm={async () => {
							await removeAgent(selectedAgent.id);
							await handleAgentDeleted();
						}}
					/>
				</>
			)}
			<RenameSessionDialog
				open={renameOpen}
				onOpenChange={setRenameOpen}
				currentName={renameSession?.config.name ?? renameSession?.id ?? ''}
				onConfirm={handleRenameConfirm}
			/>
			<DeleteDialog
				open={deleteSessionOpen}
				onOpenChange={setDeleteSessionOpen}
				title={t('common.deleteTitle', {
					entity: t('dialog-session-delete.entity'),
					name: (() => {
						const raw = sessionToDelete?.config.name || sessionToDelete?.id || '';
						return raw.length > 30 ? `${raw.slice(0, 30)}…` : raw;
					})(),
				})}
				description={t('common.deleteDescription')}
				confirmLabel={t('dialog-session-delete.confirm')}
				onConfirm={async () => {
					if (sessionToDelete) {
						await handleDeleteSession(sessionToDelete.id);
					}
				}}
			/>
			<ChatTourController
				agentsCount={agents.length}
				sessionsCount={sessions.length}
				onEnsureSidebarOpen={() => {
					setOpen(true);
					setOpenMobile(true);
				}}
			/>
		</div>
	);
};

export const ChatPage = () => (
	<AudioProvider>
		<SidebarProvider defaultOpen className="h-full min-h-0">
			<ChatPageInner />
		</SidebarProvider>
	</AudioProvider>
);
