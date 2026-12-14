import type { ContentBlock } from '@agentscope-ai/agentscope/message';
import type { PermissionContext } from '@agentscope-ai/agentscope/permission';
import type { TaskContext } from '@agentscope-ai/agentscope/state';
import {
	Activity,
	FolderOpen,
	BookText,
	BrainCircuit,
	Database,
	ListTodo,
	MessageSquare,
	PanelRight,
	RefreshCw,
	ShieldCheck,
	UsersRound,
	X,
} from 'lucide-react';
import { useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { toast } from 'sonner';

import type {
	ASRModelConfig,
	ChatModelConfig,
	PermissionMode,
	RealtimeModelConfig,
	SessionKnowledgeConfig,
	TTSModelConfig,
	UpdateSessionRequest,
} from '@/api';
import { asrApi, sessionApi } from '@/api';
import { assistantClientTools, assistantScope, runApi } from '@/api/runs';
import MCPSvg from '@/assets/images/mcp.svg?react';
import { ChatContent } from '@/components/chat/ChatContent.tsx';
import { SubagentHitlCard } from '@/components/chat/SubagentHitlCard';
import { SettingsDialog } from '@/components/dialog/SettingsDialog';
import { BackgroundTasksPanel } from '@/components/panel/BackgroundTasksPanel';
import { KnowledgeBasePanel } from '@/components/panel/KnowledgeBasePanel';
import { McpPanel } from '@/components/panel/McpPanel';
import { MemoryPanel } from '@/components/panel/MemoryPanel';
import { PanelDock, type PanelDescriptor, type PanelKey } from '@/components/panel/PanelDock.tsx';
import { PermissionPanel } from '@/components/panel/PermissionPanel';
import { SkillPanel } from '@/components/panel/SkillPanel';
import { TaskPanel } from '@/components/panel/TaskPanel';
import { TeamPanel } from '@/components/panel/TeamPanel';
import { KnowledgeBaseParametersPopover } from '@/components/popover/KnowledgeBaseParametersPopover';
import { ModelParametersPopover } from '@/components/popover/ModelParametersPopover';
import { ProjectPanel } from '@/components/projects/ProjectPanel';
import { ProjectSwitcher } from '@/components/projects/Projects';
import { LlmSelect } from '@/components/select/LlmSelect';
import { PermissionModeSelect } from '@/components/select/PermissionModeSelect.tsx';
import { RealtimeModelSelect } from '@/components/select/RealtimeModelSelect';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
	ResizableHandle,
	ResizablePanel,
	ResizablePanelGroup,
} from '@/components/ui/resizable.tsx';
import { Sheet, SheetClose, SheetContent, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { SidebarTrigger } from '@/components/ui/sidebar';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { SettingsContext } from '@/context/SettingsContext';
import { useAssistantTurns } from '@/hooks/useAssistantTurns';
import { useAvailableASRModels } from '@/hooks/useAvailableASRModels';
import { findChatModelCard, useAvailableModels } from '@/hooks/useAvailableModels';
import { useAvailableRealtimeModels } from '@/hooks/useAvailableRealtimeModels';
import { useBackgroundTasks } from '@/hooks/useBackgroundTasks';
import { useHarnessCapabilities } from '@/hooks/useHarnessCapabilities';
import { useKnowledgeBaseMiddlewareSchema } from '@/hooks/useKnowledgeBaseMiddlewareSchema';
import { useKnowledgeBases } from '@/hooks/useKnowledgeBases';
import { useMessages } from '@/hooks/useMessages';
import { groupOutputs, useOutputs } from '@/hooks/useProjects';
import { useRealtimeVoice } from '@/hooks/useRealtimeVoice';
import { useSessions } from '@/hooks/useSessions';
import { useWorkspace } from '@/hooks/useWorkspace.ts';
import { useWorkspaceStatus } from '@/hooks/useWorkspaceStatus';
import { useTranslation } from '@/i18n/useI18n';
import { prepareChatFile } from '@/lib/chat-attachments';
import { officeExtensions } from '@/lib/document-preview';
import { getPendingHitlCalls } from '@/lib/pendingToolCalls';

const REALTIME_EXCLUDED_ENUM_VALUES: Record<string, unknown[]> = {
	turn_detection: ['none'],
};

interface ChatViewportProps {
	assistant: boolean;
	assistantLoading: boolean;
	/**
	 * The agent that owns the session being viewed. May be the
	 * user-facing leader agent or — when drilled into a team member
	 * via the URL's `:memberId` slot — a worker agent.
	 */
	agentId: string | null;
	/**
	 * The session whose messages, model config, permission mode, and
	 * workspace drive every control rendered here.
	 */
	sessionId: string | null;
	/**
	 * Optional hook invoked when a server-side change to this session
	 * or its team arrives on the SSE stream. The outer page owns the
	 * session list that backs the sidebar, so it must be told to
	 * refetch too; passing this callback wires that signal up.
	 */
	onSessionsChanged?: () => void;
	/**
	 * Owner-wide reminders for unfinished runs in other sessions. Rendered here
	 * but owned above, because this viewport remounts per session and would
	 * otherwise forget what it had already announced.
	 */
	inbox?: React.ReactNode;
}

/** Maximum number of panels stacked in a single dock column. */
const MAX_PANELS_PER_COLUMN = 2;

/** localStorage key holding the dock layout across page navigations. */
const PANEL_LAYOUT_KEY = 'chat_panel_layout';

// Typed as a full Record so adding a PanelKey without listing it here
// is a compile error rather than a silently unrestorable panel.
const KNOWN_PANELS: Record<PanelKey, true> = {
	outputs: true,
	plan: true,
	mcp: true,
	skill: true,
	permission: true,
	knowledge: true,
	memory: true,
	team: true,
	background: true,
};

/**
 * Restore the persisted dock layout, dropping anything that is no
 * longer a known panel (keys get renamed/removed across releases).
 *
 * @returns The stored layout, or an empty one when absent or corrupt.
 */
function loadPanelLayout(): PanelKey[][] {
	try {
		const parsed: unknown = JSON.parse(localStorage.getItem(PANEL_LAYOUT_KEY) ?? '[]');
		if (!Array.isArray(parsed)) return [];
		return parsed
			.map((column: unknown) =>
				Array.isArray(column)
					? column.filter((key): key is PanelKey => key in KNOWN_PANELS)
					: [],
			)
			.filter((column) => column.length > 0);
	} catch {
		return [];
	}
}

/**
 * Insert a panel into the dock layout. Scans columns left to right and
 * appends to the first one with spare room; if every column is full a
 * new rightmost column is created. No-op when the panel is already
 * open.
 *
 * @param layout - The current column/panel arrangement.
 * @param key - The panel to open.
 * @returns A new layout array (the input is never mutated).
 */
function openPanelInLayout(layout: PanelKey[][], key: PanelKey): PanelKey[][] {
	if (layout.some((column) => column.includes(key))) return layout;
	const targetIndex = layout.findIndex((column) => column.length < MAX_PANELS_PER_COLUMN);
	if (targetIndex === -1) return [...layout, [key]];
	return layout.map((column, index) => (index === targetIndex ? [...column, key] : column));
}

/**
 * Remove a panel from the dock layout, dropping its column entirely if
 * it becomes empty.
 *
 * @param layout - The current column/panel arrangement.
 * @param key - The panel to close.
 * @returns A new layout array (the input is never mutated).
 */
function closePanelInLayout(layout: PanelKey[][], key: PanelKey): PanelKey[][] {
	return layout
		.map((column) => column.filter((panelKey) => panelKey !== key))
		.filter((column) => column.length > 0);
}

/**
 * The right-hand main panel of the chat page — every UI element that
 * operates on a single `(agentId, sessionId)` pair lives here:
 * model selector, permission mode select, message stream, workspace
 * drawer, and the team sidebar.
 *
 * Self-contained by design. The outer page passes in the
 * `(agentId, sessionId)` it wants displayed (which may be the leader
 * session or a focused team member's session) and this component
 * does the rest — fetching the session view, syncing local UI state
 * with it, and writing changes back to the same session. Switching
 * between leader and member is just a prop change; no internal
 * branching is needed.
 *
 * @param agentId - The agent to operate on. `null` while no agent is
 *   selected yet (renders an empty / disabled state).
 * @param sessionId - The session to operate on. `null` while no
 *   session is selected yet.
 * @returns The right-side main JSX of the chat page.
 */
export function ChatViewport({
	agentId,
	sessionId,
	assistant,
	assistantLoading,
	onSessionsChanged,
	inbox,
}: ChatViewportProps) {
	const { t } = useTranslation();
	const capabilities = useHarnessCapabilities();
	const navigate = useNavigate();
	const conversation = useAssistantTurns(agentId, sessionId, !!capabilities.data?.assistant_chat);
	const workspaceModeKey = JSON.stringify(['chat-workspace-mode', ...assistantScope()]);
	const [workspaceMode, setWorkspaceMode] = useState<'chat' | 'workspace'>(
		() => (localStorage.getItem(workspaceModeKey) as 'chat' | 'workspace') || 'chat',
	);
	const isWorkspace = workspaceMode === 'workspace';
	useEffect(() => {
		localStorage.setItem(workspaceModeKey, workspaceMode);
	}, [workspaceModeKey, workspaceMode]);
	const draftFiles = useRef(new WeakMap<ContentBlock, File>());
	// A paused service must still allow input to an already accepted conversation.
	const assistantTurnsEnabled =
		assistant && (!!conversation.active || capabilities.data?.core_runs === true);
	const review = (conversation.active ?? conversation.turns[0])?.team;
	const knowledgeDisabled = capabilities.data?.knowledge_base_enabled === false;
	const { sessions, refetch: refetchSessions } = useSessions(agentId);
	const { groups } = useAvailableModels();
	const { groups: realtimeGroups } = useAvailableRealtimeModels();
	const { groups: asrGroups, loading: asrModelsLoading } = useAvailableASRModels();

	const [selectedModel, setSelectedModel] = useState<ChatModelConfig | null>(null);
	const [selectedFallbackModel, setSelectedFallbackModel] = useState<ChatModelConfig | null>(
		null,
	);
	const [selectedTTSModel, setSelectedTTSModel] = useState<TTSModelConfig | null>(null);
	const [selectedASRModel, setSelectedASRModel] = useState<ASRModelConfig | null>(null);
	const [selectedRealtimeModel, setSelectedRealtimeModel] = useState<RealtimeModelConfig | null>(
		null,
	);
	const [selectedKnowledgeConfig, setSelectedKnowledgeConfig] =
		useState<SessionKnowledgeConfig | null>(null);
	const [selectedPermissionMode, setSelectedPermissionMode] = useState<string>('default');
	const [tasksContext, setTasksContext] = useState<TaskContext | null>(null);
	const [permissionContext, setPermissionContext] = useState<PermissionContext | null>(null);
	const [configPending, setConfigPending] = useState(false);
	// Dock layout: columns laid out left→right, each holding up to 2
	// panels stacked top→bottom. Open order determines placement.
	// Persisted so leaving and returning to /chat keeps the same panels.
	const [panelLayout, setPanelLayout] = useState<PanelKey[][]>(loadPanelLayout);
	const viewportRef = useRef<HTMLElement>(null);
	const [panelsInSheet, setPanelsInSheet] = useState(false);
	const { setOpen: setSettingsOpen, openTab } = useContext(SettingsContext);
	// Dismissing the narrow-screen overlay must preserve the desktop layout.
	const [sheetOpen, setSheetOpen] = useState(false);
	const [selectedSheetPanel, setSelectedSheetPanel] = useState<PanelKey | null>(null);

	useEffect(() => {
		const viewport = viewportRef.current;
		if (!viewport) return;
		let frame = 0;
		// Measure available chat space, including changes to the app sidebars.
		const observer = new ResizeObserver(([entry]) => {
			// Change layout in the next frame, outside the observer's delivery loop.
			window.cancelAnimationFrame(frame);
			frame = window.requestAnimationFrame(() => {
				setPanelsInSheet(entry.contentRect.width < 768);
			});
		});
		observer.observe(viewport);
		return () => {
			observer.disconnect();
			window.cancelAnimationFrame(frame);
		};
	}, []);

	const baseLayout = capabilities.data?.agentic_memory
		? panelLayout
		: panelLayout
				.map((column) => column.filter((key) => key !== 'memory'))
				.filter((column) => column.length);
	const availableLayout =
		capabilities.data?.projects && sessionId
			? baseLayout
			: baseLayout
					.map((col) => col.filter((k) => k !== 'outputs'))
					.filter((col) => col.length);
	const dockLayout = panelsInSheet ? [] : availableLayout;
	const sheetPanelKeys = availableLayout.flat();
	const activeSheetPanel =
		selectedSheetPanel && sheetPanelKeys.includes(selectedSheetPanel)
			? selectedSheetPanel
			: sheetPanelKeys[0];

	useEffect(() => {
		localStorage.setItem(PANEL_LAYOUT_KEY, JSON.stringify(panelLayout));
	}, [panelLayout]);

	// When the viewport agent differs from the outer page's selected
	// agent (i.e. user drilled into a team member), `refetchSessions`
	// only refreshes the member's session list, so we also fire the
	// parent's refetch to keep its copy in sync.
	//
	// Surfacing the team panel here is what makes a team visible at all
	// — `TeamCreate` / `AgentCreate` / `AgentInvite` are agent tools, so
	// the user never opened a dialog that could have opened the panel.
	// `team_updated` also fires on `TeamDelete` and carries no payload,
	// hence checking the refetched list rather than opening blindly.
	const handleTeamUpdated = useCallback(async () => {
		const next = await refetchSessions();
		if (next.some((v) => v.session.id === sessionId && v.team)) {
			// `openPanelInLayout`, not `togglePanel` — the latter would
			// close a panel the user already has open.
			setPanelLayout((layout) => openPanelInLayout(layout, 'team'));
		}
		onSessionsChanged?.();
	}, [refetchSessions, sessionId, onSessionsChanged, setPanelLayout]);

	// Auto-naming replaced the session's placeholder name. The outer
	// page shares this cached list whenever both are looking at the same
	// agent; when they are not — drilled into a team member — it needs
	// its own nudge.
	const handleSessionUpdated = useCallback(async () => {
		await refetchSessions();
		onSessionsChanged?.();
	}, [refetchSessions, onSessionsChanged]);

	// Surface the plan panel the first time a session's tasks arrive over
	// the stream, and only then — reopening it on every update would undo
	// the user closing it. `state_updated` also fires for permission-only
	// changes and always carries `tasks_context`, hence gating on a
	// non-empty task list rather than the field being present.
	const taskPanelOpenedForRef = useRef<string | null>(null);
	const handleStateUpdated = useCallback(
		(value: Record<string, unknown>) => {
			if (value.tasks_context) {
				const incoming = value.tasks_context as TaskContext;
				setTasksContext(incoming);
				if (incoming.tasks.length > 0 && taskPanelOpenedForRef.current !== sessionId) {
					taskPanelOpenedForRef.current = sessionId;
					setPanelLayout((layout) => openPanelInLayout(layout, 'plan'));
				}
			}
			if (value.permission_context) {
				setPermissionContext(value.permission_context as PermissionContext);
			}
		},
		[sessionId, setPanelLayout],
	);

	const realtimeVoice = useRealtimeVoice(agentId, sessionId);
	const voiceBusy = realtimeVoice.state === 'active' || realtimeVoice.state === 'connecting';
	const {
		msgs,
		loading: messagesLoading,
		phase,
		activeReplyId,
		queuedCount,
		queuedItems,
		queueReorderDisabled,
		send,
		updateQueued,
		deleteQueued,
		steerQueued,
		moveQueued,
		reorderQueued,
		onUserConfirm,
		onClientExternalToolResult,
		onExternalExecutionResult,
		onSubagentConfirm,
		subagentHitl,
		interrupt,
	} = useMessages(agentId, sessionId, {
		onTeamUpdated: handleTeamUpdated,
		onStateUpdated: handleStateUpdated,
		onSessionUpdated: handleSessionUpdated,
		isRealtimeAudioActive: () => voiceBusy,
		sendRealtimeUserConfirm: realtimeVoice.userConfirm,
		sendRealtimeExternalExecutionResult: realtimeVoice.externalExecutionResult,
	});
	const {
		mcps,
		loading: mcpsLoading,
		addMcps,
		addMcpsFromLibrary,
		removeMcp,
		skills,
		skillsLoading,
		uploadSkill,
		addSkillsFromLibrary,
		removeSkill,
	} = useWorkspace(agentId, sessionId);
	const { knowledgeBases, loading: knowledgeBasesLoading } = useKnowledgeBases();
	const { schema: kbMiddlewareSchema } = useKnowledgeBaseMiddlewareSchema();

	// Toggle a panel open/closed from the top-bar buttons.
	const togglePanel = useCallback(
		(key: PanelKey) => {
			setPanelLayout((layout) =>
				layout.some((column) => column.includes(key))
					? closePanelInLayout(layout, key)
					: openPanelInLayout(layout, key),
			);
		},
		[setPanelLayout],
	);

	// Close a panel (driven by the panel's own close button).
	const closePanel = useCallback(
		(key: PanelKey) => {
			setPanelLayout((layout) => closePanelInLayout(layout, key));
		},
		[setPanelLayout],
	);

	const isPanelOpen = useCallback(
		(key: PanelKey) => panelLayout.some((column) => column.includes(key)),
		[panelLayout],
	);
	const backgroundOpen = isPanelOpen('background');
	const {
		data: backgroundData,
		isPending: backgroundLoading,
		error: backgroundError,
		isPaused: backgroundPaused,
		isFetching: backgroundRefreshing,
		dataUpdatedAt: backgroundUpdatedAt,
		refetch: refetchBackground,
		visible: backgroundVisible,
	} = useBackgroundTasks(
		sessionId,
		panelsInSheet ? sheetOpen && activeSheetPanel === 'background' : backgroundOpen,
	);
	const backgroundUnavailable = !!backgroundError || backgroundPaused;

	/**
	 * Persist a knowledge-base attachment change. `null` detaches every
	 * knowledge base from this session, removing the `RAGMiddleware`.
	 *
	 * Declared above `panels` (rather than alongside the other model
	 * handlers below) because `panels` is built inside `useMemo` and
	 * references this handler eagerly — a later `const` would still be
	 * in the temporal dead zone when the memo factory runs on first
	 * render.
	 *
	 * @param config - New attachment, or `null` to detach all.
	 */
	/**
	 * Persist a session config change, applying it locally only once
	 * the server accepts it.
	 *
	 * The backend rejects config writes with 409 while a chat run holds
	 * the session, so an optimistic update would leave the control
	 * showing a value the session does not have. Waiting for the
	 * response keeps the control on its previous value with no rollback
	 * bookkeeping; `client.ts` has already surfaced the error toast by
	 * the time we land in `catch`.
	 *
	 * Declared above `panels` for the same temporal-dead-zone reason as
	 * `handleKnowledgeConfigChange` below.
	 *
	 * @param body - The PATCH body.
	 * @param apply - Mirrors the change into local state on success.
	 */
	const patchConfig = useCallback(
		async (body: UpdateSessionRequest, apply: () => void) => {
			if (!sessionId || !agentId) return;
			setConfigPending(true);
			try {
				await sessionApi.update(sessionId, agentId, body);
				apply();
				await refetchSessions();
			} catch {
				// Toast already shown; local state deliberately untouched.
			} finally {
				setConfigPending(false);
			}
		},
		[sessionId, agentId, refetchSessions],
	);

	const handleKnowledgeConfigChange = useCallback(
		async (config: SessionKnowledgeConfig | null) => {
			await patchConfig({ knowledge_config: config }, () =>
				setSelectedKnowledgeConfig(config),
			);
		},
		[patchConfig],
	);

	// Declared above `panels` — the memo factory reads `view.team`
	// eagerly on first render, so a later `const` would still be in
	// the temporal dead zone.
	const view = sessions.find((v) => v.session.id === sessionId) ?? null;
	const inventory = useOutputs(
		agentId,
		sessionId,
		true,
		!!view && (msgs.length > 0 || conversation.turns.length > 0),
	);
	const documentCount = groupOutputs(inventory.data?.files ?? []).length;

	const { status: workspaceStatus, refetch: refetchWorkspaceStatus } = useWorkspaceStatus(
		agentId,
		sessionId,
		view?.session.config.cwd ?? null,
	);

	// A finished reply is the one moment the agent may have changed the
	// working tree, and it is why nothing polls for git status. Watching
	// `phase` rather than the REPLY_END event also covers the interrupt
	// timeout, which reaches idle without one.
	const prevPhaseRef = useRef(phase);
	useEffect(() => {
		const wasRunning = prevPhaseRef.current !== 'idle';
		prevPhaseRef.current = phase;
		if (wasRunning && phase === 'idle') void refetchWorkspaceStatus();
	}, [phase, refetchWorkspaceStatus]);

	// Build the panel descriptors with live data. Rebuilt on every
	// data change so the dock always renders the latest state — the
	// dock itself stays free of any data dependency.
	const panels = useMemo<Record<PanelKey, PanelDescriptor>>(
		() => ({
			outputs: {
				title: t('projects.panel'),
				icon: <FolderOpen className="size-4" />,
				content:
					agentId && sessionId ? (
						<ProjectPanel key={sessionId} agent={agentId} session={sessionId} />
					) : null,
			},
			background: {
				title: (
					<span className="flex items-center gap-2">
						{t('panel.background.title')}
						{backgroundData && !backgroundUnavailable && (
							<Badge variant="outline" className="tabular-nums">
								{t('panel.background.runningCount', {
									count: backgroundData.tasks.filter(
										(task) => task.status === 'running',
									).length,
								})}
							</Badge>
						)}
					</span>
				),
				icon: <Activity className="size-4" />,
				actions: (
					<Button
						variant="ghost"
						size="icon-sm"
						aria-label={t('panel.background.refresh')}
						tooltip={t('panel.background.refresh')}
						disabled={!sessionId || backgroundRefreshing}
						onClick={() => void refetchBackground()}
					>
						<RefreshCw
							className={
								backgroundRefreshing ? 'motion-safe:animate-spin' : undefined
							}
						/>
					</Button>
				),
				content: (
					<BackgroundTasksPanel
						key={sessionId}
						sessionId={sessionId}
						tasks={backgroundData?.tasks}
						loading={backgroundLoading && !backgroundUnavailable}
						error={backgroundUnavailable}
						refreshing={backgroundRefreshing}
						visible={backgroundVisible}
						updatedAt={backgroundUpdatedAt}
						onRefresh={() => void refetchBackground()}
					/>
				),
			},
			plan: {
				title: t('panel.plan.title'),
				icon: <ListTodo className="size-4" />,
				content: <TaskPanel tasksContext={tasksContext} />,
			},
			mcp: {
				title: 'MCP',
				icon: <MCPSvg className="size-4" />,
				content: (
					<McpPanel
						mcps={mcps}
						loading={mcpsLoading}
						onAdd={addMcps}
						onAddFromLibrary={addMcpsFromLibrary}
						onRemove={removeMcp}
					/>
				),
			},
			skill: {
				title: t('panel.skill.title'),
				icon: <BookText className="size-4" />,
				content: (
					<SkillPanel
						skills={skills}
						loading={skillsLoading}
						onUpload={uploadSkill}
						onAddFromLibrary={addSkillsFromLibrary}
						onRemove={removeSkill}
					/>
				),
			},
			permission: {
				title: (
					<span className="flex items-center gap-x-2">
						{t('panel.permission.title')}
						{permissionContext?.mode ? (
							<Badge variant="outline" className="capitalize">
								{t('panel.permission.mode', { mode: permissionContext.mode })}
							</Badge>
						) : null}
					</span>
				),
				icon: <ShieldCheck className="size-4" />,
				content: <PermissionPanel permissionContext={permissionContext} />,
			},
			memory: {
				title: t('memory.title'),
				icon: <BrainCircuit className="size-4" />,
				content: agentId ? (
					<MemoryPanel key={agentId} agentId={agentId} idle={phase === 'idle'} />
				) : (
					<p>{t('memory.pickAgent')}</p>
				),
			},
			knowledge: {
				title: (
					<span className="flex items-center gap-x-2">
						{t('panel.knowledge.title')}
						{selectedKnowledgeConfig?.knowledge_base_ids.length ? (
							<Badge variant="outline">
								{selectedKnowledgeConfig.knowledge_base_ids.length}
							</Badge>
						) : null}
					</span>
				),
				icon: <Database className="size-4" />,
				actions: !knowledgeDisabled && (
					<KnowledgeBaseParametersPopover
						value={selectedKnowledgeConfig}
						schema={kbMiddlewareSchema}
						onChange={handleKnowledgeConfigChange}
						disabled={!sessionId}
					/>
				),
				content: knowledgeDisabled ? (
					<p>{t('knowledge.disabled')}</p>
				) : (
					<KnowledgeBasePanel
						knowledgeBases={knowledgeBases}
						loading={knowledgeBasesLoading}
						value={selectedKnowledgeConfig}
						onChange={handleKnowledgeConfigChange}
						disabled={!sessionId}
					/>
				),
			},
			team: {
				title: (
					<span className="flex items-center gap-x-2">
						{t('common.team')}
						{view?.team || review ? (
							<Badge variant="outline">
								{view?.team?.members.length ?? review?.members.length}
							</Badge>
						) : null}
					</span>
				),
				icon: <UsersRound className="size-4" />,
				content: (
					<TeamPanel
						team={view?.team ?? null}
						review={review}
						leader={agentId}
						currentSessionId={sessionId}
					/>
				),
			},
		}),
		[
			t,
			agentId,
			phase,
			backgroundData,
			backgroundUnavailable,
			backgroundLoading,
			backgroundRefreshing,
			backgroundUpdatedAt,
			backgroundVisible,
			refetchBackground,
			tasksContext,
			mcps,
			mcpsLoading,
			addMcps,
			addMcpsFromLibrary,
			removeMcp,
			skills,
			skillsLoading,
			uploadSkill,
			addSkillsFromLibrary,
			removeSkill,
			permissionContext,
			knowledgeDisabled,
			knowledgeBases,
			knowledgeBasesLoading,
			selectedKnowledgeConfig,
			kbMiddlewareSchema,
			handleKnowledgeConfigChange,
			sessionId,
			view,
			review,
		],
	);

	// Safety net for a `view` that never arrives. A session created from
	// the outer page reaches this list on its own, since both mount the
	// same cached query — but not when the two are looking at different
	// agents (drilled into a team member), and not for a write that
	// happened outside either. Without a `view` every effect below
	// early-returns on `!view`, leaving the model select and friends
	// pinned to whatever the previously-viewed session had configured.
	useEffect(() => {
		if (!sessionId) return;
		if (view) return;
		refetchSessions();
	}, [sessionId, view, refetchSessions]);

	// Reset local UI state when the target session changes. Otherwise
	// the model select (and disabled-state guards on `send`) would
	// show the previous session's model during the in-flight window
	// before `view` repopulates — and an immediate send would post to
	// a session whose backend config doesn't actually have that model.
	useEffect(() => {
		setSelectedModel(null);
		setSelectedFallbackModel(null);
		setSelectedTTSModel(null);
		setSelectedASRModel(null);
		setSelectedRealtimeModel(null);
		setSelectedKnowledgeConfig(null);
	}, [sessionId]);

	const selectedModelCard = useMemo(
		() => findChatModelCard(groups, selectedModel),
		[groups, selectedModel],
	);
	const modelInputTypes = (selectedModelCard?.input_types ?? []).filter(
		(t) =>
			/^(image|video|audio|text)\/.+/.test(t) ||
			t === 'application/pdf' ||
			t.startsWith('application/vnd.') ||
			t.startsWith('application/msword'),
	);

	const selectedRealtimeModelCard = useMemo(() => {
		if (!selectedRealtimeModel) return null;
		for (const items of Object.values(realtimeGroups)) {
			for (const { credential, models } of items) {
				if (credential.id !== selectedRealtimeModel.credential_id) continue;
				const card = models.find(
					(model) =>
						model.model_type === selectedRealtimeModel.type &&
						model.name === selectedRealtimeModel.model,
				);
				if (card) return card;
			}
		}
		return null;
	}, [realtimeGroups, selectedRealtimeModel]);
	const realtimeUsesSessionChat =
		selectedRealtimeModelCard?.delegation_backend === 'session_chat';

	const selectedASRModelCard = useMemo(() => {
		if (!selectedASRModel) return null;
		for (const item of asrGroups[selectedASRModel.type] ?? []) {
			if (item.credential.id !== selectedASRModel.credential_id) continue;
			const card = item.models.find((model) => model.name === selectedASRModel.model);
			if (card) return card;
		}
		return null;
	}, [asrGroups, selectedASRModel]);

	/**
	 * Pick the first model the available-models endpoint surfaces, used
	 * as a sensible default when the current session has no model
	 * configured yet.
	 *
	 * @returns The first available `ChatModelConfig`, or `null` when
	 *   no credentials / models are configured.
	 */
	const getFirstAvailableModel = useCallback((): ChatModelConfig | null => {
		for (const [type, items] of Object.entries(groups)) {
			const item = items.find((entry) => entry.models.length > 0);
			if (!item) continue;
			const model = item.models[0];
			return {
				type,
				credential_id: item.credential.id,
				model: model.name,
				model_class: model.model_class,
				parameters: {},
			};
		}
		return null;
	}, [groups]);

	// Seed tasks + permission from the session snapshot ONCE per
	// session, then leave them to the CustomEvent(name="state_updated")
	// stream via `handleStateUpdated`.
	//
	// Seeding on every `view` change would be wrong: storage is only
	// written when a run ends, so mid-run the snapshot still holds the
	// run-start values. `view` gets a new identity on every
	// `refetchSessions()` — which `team_updated` triggers — and
	// re-seeding then would silently roll both panels back to where the
	// reply started. Clearing on `!view` still matters so switching
	// sessions cannot leak the previous session's tasks or rules.
	const seededSessionRef = useRef<string | null>(null);
	useEffect(() => {
		if (!view) {
			seededSessionRef.current = null;
			setTasksContext(null);
			setPermissionContext(null);
			return;
		}
		if (seededSessionRef.current === view.session.id) return;
		seededSessionRef.current = view.session.id;
		const state = view.session.state as Record<string, unknown> | undefined;
		setTasksContext((state?.tasks_context as TaskContext) ?? null);
		setPermissionContext((state?.permission_context as PermissionContext) ?? null);
	}, [view]);

	// Only show a model as active after it has been saved to the session. A catalog
	// refresh may rerun this effect while the first automatic selection is in flight.
	const seededModelRef = useRef('');
	useEffect(() => {
		if (!view) return;
		const sessionModel = view.session.config.chat_model_config;
		setSelectedModel(sessionModel ?? null);
		if (sessionModel) seededModelRef.current = '';
		else if (sessionId && agentId && !configPending) {
			const first = getFirstAvailableModel();
			const key = JSON.stringify([sessionId, first]);
			if (first && seededModelRef.current !== key) {
				seededModelRef.current = key;
				setConfigPending(true);
				void sessionApi
					.update(sessionId, agentId, { chat_model_config: first }, { silent: true })
					.then(() => refetchSessions())
					.catch(() => {})
					.finally(() => setConfigPending(false));
			}
		}

		setSelectedFallbackModel(view.session.config.fallback_chat_model_config ?? null);
		setSelectedTTSModel(view.session.config.tts_model_config ?? null);
		setSelectedASRModel(view.session.config.asr_model_config ?? null);
		setSelectedRealtimeModel(view.session.config.realtime_model_config ?? null);
		setSelectedKnowledgeConfig(view.session.config.knowledge_config ?? null);
	}, [view, getFirstAvailableModel, sessionId, agentId, refetchSessions, configPending]);

	// Sync selectedPermissionMode when the session changes. Same
	// loading-window guard as above — don't reset the displayed mode
	// to "default" while the new session view is still on the wire.
	useEffect(() => {
		if (!view) return;
		const context = view.session.state?.permission_context as PermissionContext | undefined;
		setSelectedPermissionMode(context?.mode ?? 'default');
		if (context) setPermissionContext(context);
	}, [sessionId, view]);

	/**
	 * Persist a model change to the session and refetch so the local
	 * view picks up the new value.
	 *
	 * @param config - New chat model config; `null` is ignored
	 *   because the primary selector does not allow clearing.
	 */
	const handleLlmChange = async (config: ChatModelConfig | null) => {
		if (!config) return;
		await patchConfig({ chat_model_config: config }, () => setSelectedModel(config));
	};

	/**
	 * Persist a parameter change on the currently selected model.
	 *
	 * @param parameters - New parameter map (model-provider specific).
	 */
	const handleParametersChange = async (parameters: Record<string, unknown>) => {
		if (!selectedModel) return;
		const updated = { ...selectedModel, parameters };
		await patchConfig({ chat_model_config: updated }, () => setSelectedModel(updated));
	};

	/**
	 * Persist a fallback-model change. `null` clears the fallback.
	 *
	 * @param config - New fallback config or `null` to clear.
	 */
	const handleFallbackChange = async (config: ChatModelConfig | null) => {
		await patchConfig({ fallback_chat_model_config: config }, () =>
			setSelectedFallbackModel(config),
		);
	};

	/**
	 * Persist a TTS model change. `null` disables TTS.
	 *
	 * @param config - New TTS config or `null` to disable.
	 */
	const handleTTSChange = async (config: TTSModelConfig | null) => {
		await patchConfig({ tts_model_config: config }, () => setSelectedTTSModel(config));
	};

	/** Persist an ASR model change. `null` disables speech input. */
	const handleASRChange = async (config: ASRModelConfig | null) => {
		await patchConfig({ asr_model_config: config }, () => setSelectedASRModel(config));
	};

	/** Persist the model used by browser realtime voice mode. */
	const handleRealtimeModelChange = async (config: RealtimeModelConfig | null) => {
		await patchConfig({ realtime_model_config: config }, () =>
			setSelectedRealtimeModel(config),
		);
	};

	/** Persist parameters for the browser realtime voice model. */
	const handleRealtimeParametersChange = async (parameters: Record<string, unknown>) => {
		if (!selectedRealtimeModel) return;
		const updated = { ...selectedRealtimeModel, parameters };
		await patchConfig({ realtime_model_config: updated }, () =>
			setSelectedRealtimeModel(updated),
		);
	};

	/** Transcribe one browser recording with the configured batch ASR model. */
	const handleTranscribe = useCallback(
		async (file: File) => {
			if (!selectedASRModel || selectedASRModelCard?.realtime) return '';
			const response = await asrApi.transcribe({
				file,
				credentialId: selectedASRModel.credential_id,
				model: selectedASRModel.model,
				parameters: selectedASRModel.parameters,
			});
			return response.text;
		},
		[selectedASRModel, selectedASRModelCard],
	);

	/**
	 * Persist a permission-mode change.
	 *
	 * @param mode - New permission mode (e.g. `default`, `explore`).
	 */
	/**
	 * Persist a new working directory.
	 *
	 * Nothing local mirrors it — the value is read straight off the
	 * session view, which `patchConfig` refetches on success.
	 *
	 * @param next - Directory relative to the workspace root, or `null`
	 *   for the root itself.
	 */
	const handleCwdChange = async (next: string | null) => {
		// Bypasses `patchConfig`: the dialog shows the failure inline and
		// stays open on it, so the toast would be a duplicate and the
		// swallowed rejection would let the dialog close as if it worked.
		if (!sessionId || !agentId) return;
		setConfigPending(true);
		try {
			await sessionApi.update(sessionId, agentId, { cwd: next }, { silent: true });
			await refetchSessions();
		} finally {
			setConfigPending(false);
		}
	};

	const handlePermissionModeChange = async (mode: PermissionMode) => {
		await patchConfig({ permission_mode: mode }, () => setSelectedPermissionMode(mode));
	};

	// A message sent to an open delegation changes its instructions and can discard a
	// finished draft, so the composer says what typing does before the user types.
	const activeRun = conversation.active;
	// While a delegation waits on its receipts or settles a cancel, messages are refused.
	const accepting = ['queued', 'running', 'waiting_user'].includes(activeRun?.state ?? '');
	const teamHint =
		activeRun?.team && accepting
			? activeRun.reason === 'team_approval'
				? 'teamReview.approveHint'
				: 'teamReview.reviseHint'
			: null;

	return (
		<>
			<main ref={viewportRef} className="flex size-full min-w-0">
				<ResizablePanelGroup orientation="horizontal">
					<ResizablePanel
						className="flex flex-1 bg-canvas"
						minSize={panelsInSheet ? '100%' : '24rem'}
					>
						<div className="flex flex-col flex-1 min-h-0 min-w-0 overflow-x-hidden">
							<div className="flex flex-col gap-2">
								<div className="@container flex min-h-14 flex-row items-center gap-x-1 justify-between border-b border-border/60 px-2 sm:px-4">
									<div
										className={
											panelsInSheet
												? 'flex min-w-0 flex-1 items-center gap-x-1'
												: 'flex min-w-0 flex-row items-center gap-x-1'
										}
									>
										<SidebarTrigger className="md:hidden" />
										<ProjectSwitcher agent={agentId} session={sessionId} />
										{/* The open session. The sidebar is the only other
										    place the name appears, and it collapses
										    on mobile — so on a narrow screen this is
										    the only thing saying which conversation
										    is on screen.

										    Withheld until the session has something
										    in it: an untouched one is still named
										    after the timestamp it was created at,
										    and a date is worse than no title at all.
										    The first reply replaces that with a real
										    one. */}
										{view?.team ? (
											<Button
												variant="ghost"
												size="sm"
												className="min-w-0"
												onClick={() => {
													setWorkspaceMode('workspace');
													setPanelLayout((layout) =>
														openPanelInLayout(layout, 'team'),
													);
													if (panelsInSheet) {
														setSelectedSheetPanel('team');
														setSheetOpen(true);
													}
												}}
											>
												<UsersRound />
												<span className="truncate">
													{view.team.team.data.name}
												</span>
											</Button>
										) : (
											msgs.length > 0 && (
												<span
													className="hidden @2xl:block truncate px-2 text-sm text-muted-foreground"
													title={view?.session.config.name}
												>
													{view?.session.config.name}
												</span>
											)
										)}
									</div>
									<div className="flex shrink-0 items-center gap-0.5 @max-xl:[&_button]:px-2">
										{capabilities.data?.projects && sessionId && (
											<Button
												variant={
													isPanelOpen('outputs') ? 'secondary' : 'ghost'
												}
												size="sm"
												aria-label={t('projects.panel')}
												tooltip={t('projects.panel')}
												aria-pressed={isPanelOpen('outputs')}
												onClick={() => {
													if (panelsInSheet) {
														setPanelLayout((layout) =>
															openPanelInLayout(layout, 'outputs'),
														);
														setSelectedSheetPanel('outputs');
														setSheetOpen(true);
													} else togglePanel('outputs');
												}}
											>
												<FolderOpen />
												<span className="hidden @2xl:inline">
													{t('projects.outputs')} {documentCount || ''}
												</span>
											</Button>
										)}
										{inbox}
										<Button
											variant={isWorkspace ? 'secondary' : 'ghost'}
											size="sm"
											className="gap-1 px-2"
											onClick={() =>
												setWorkspaceMode(isWorkspace ? 'chat' : 'workspace')
											}
										>
											{isWorkspace ? <MessageSquare /> : <PanelRight />}
											<span className="sr-only @xl:not-sr-only">
												{isWorkspace
													? t('chat.chatMode')
													: t('chat.workspaceMode')}
											</span>
										</Button>
									</div>
								</div>
							</div>
							{realtimeUsesSessionChat && (
								<div
									className={
										'flex min-h-7 items-center justify-end gap-1.5 px-2 ' +
										'text-xs text-muted-foreground'
									}
								>
									<BrainCircuit className="size-3.5 shrink-0" />
									<span className="max-w-full truncate">
										{selectedModel
											? t('realtime.backendFollows', {
													model: selectedModel.model,
												})
											: t('realtime.backendMissing')}
									</span>
								</div>
							)}
							<div className="flex flex-1 justify-center min-h-0 overflow-hidden relative [--chat-content-w:48rem]">
								<ChatContent
									onEdit={
										capabilities.data?.message_edits &&
										assistantTurnsEnabled &&
										agentId &&
										sessionId &&
										view &&
										!view.team &&
										!activeRun &&
										!conversation.error &&
										!queuedCount &&
										!voiceBusy &&
										phase === 'idle'
											? async (target) => {
													const next = await runApi.edit({
														...assistantClientTools(agentId, sessionId),
														...target,
														agent_id: agentId,
														session_id: sessionId,
													});
													await refetchSessions();
													onSessionsChanged?.();
													navigate(
														`/chat/${next.agent_id}/${next.session_id}`,
													);
												}
											: undefined
									}
									onPptSend={
										assistant &&
										!view?.team &&
										!conversation.active &&
										capabilities.data?.core_runs &&
										capabilities.data.plugins?.includes('ppt-master')
											? (blocks, style) =>
													conversation.send(
														blocks,
														draftFiles.current,
														modelInputTypes,
														style,
													)
											: undefined
									}
									teamMode={!!conversation.active?.team}
									modelControl={
										<LlmSelect
											id="tour-llm-select"
											side="top"
											plainTrigger
											className="max-w-32 text-xs sm:max-w-48 sm:text-sm"
											value={selectedModel}
											onChange={handleLlmChange}
											onAddCredential={() => openTab('credentials')}
											disabled={
												!view ||
												configPending ||
												voiceBusy ||
												phase !== 'idle' ||
												!!view.is_running
											}
										/>
									}
									permissionControl={
										<PermissionModeSelect
											id="tour-permission-mode"
											side="top"
											live={capabilities.data?.live_permission_mode}
											variant="ghost"
											className="text-muted-foreground hover:text-foreground max-sm:[&_span.truncate]:sr-only max-sm:[&_svg:last-child]:hidden"
											allowedModes={
												capabilities.data?.session_permission_modes
											}
											value={selectedPermissionMode}
											disabled={
												!view ||
												voiceBusy ||
												configPending ||
												capabilities.data === undefined
											}
											onChange={handlePermissionModeChange}
										/>
									}
									className={'max-w-[var(--chat-content-w)] w-full'}
									workspaceMode={workspaceMode}
									msgs={msgs}
									assistantTurns={conversation.turns}
									assistantTurnsEnabled={assistantTurnsEnabled}
									onTurnsChanged={() => void conversation.refresh()}
									turnsDisconnected={conversation.error}
									loading={messagesLoading}
									agentId={agentId}
									sessionId={sessionId}
									workspaceResources={{
										skills,
										mcps,
										skillsLoading,
										mcpsLoading,
										addSkillsFromLibrary,
									}}
									cwd={view?.session.config.cwd ?? null}
									onCwdChange={handleCwdChange}
									git={workspaceStatus?.git ?? null}
									onRefreshGit={refetchWorkspaceStatus}
									phase={phase}
									activeReplyId={activeReplyId}
									queuedCount={queuedCount}
									queuedItems={queuedItems}
									queueReorderDisabled={queueReorderDisabled}
									disabled={
										!view ||
										configPending ||
										voiceBusy ||
										(!!activeRun && !accepting) ||
										assistantLoading ||
										(assistantTurnsEnabled
											? conversation.pending || conversation.error
											: selectedModel === null)
									}
									onSend={
										assistantTurnsEnabled
											? (blocks) =>
													conversation.send(
														blocks,
														draftFiles.current,
														modelInputTypes,
													)
											: conversation.active
												? async (blocks) => {
														if (blocks.some((b) => b.type !== 'text')) {
															toast.error('该历史委托仅接受文字补充');
															throw new Error('需要文字补充');
														}
														await runApi.control(
															conversation.active!,
															'input',
															crypto.randomUUID(),
															blocks
																.map((b) =>
																	b.type === 'text' ? b.text : '',
																)
																.join('\n'),
														);
														await conversation.refresh();
													}
												: send
									}
									onUserConfirm={onUserConfirm}
									onClientExternalToolResult={onClientExternalToolResult}
									onExternalExecutionResult={onExternalExecutionResult}
									onInterrupt={
										conversation.active
											? () =>
													void runApi
														.control(
															conversation.active!,
															'cancel',
															crypto.randomUUID(),
														)
														.then(() => conversation.refresh())
														.catch(() => {})
											: interrupt
									}
									onUpdateQueued={updateQueued}
									onDeleteQueued={deleteQueued}
									onSteerQueued={steerQueued}
									onMoveQueued={moveQueued}
									onReorderQueued={reorderQueued}
									voiceState={realtimeVoice.state}
									onVoiceToggle={() => {
										if (
											!voiceBusy &&
											realtimeUsesSessionChat &&
											getPendingHitlCalls(msgs).length > 0
										) {
											toast.error(t('realtime.pendingChatInteraction'));
											return;
										}
										void realtimeVoice.toggle();
									}}
									voiceDisabled={
										!selectedRealtimeModel ||
										!agentId ||
										!sessionId ||
										(realtimeUsesSessionChat && !selectedModel)
									}
									asrInputTypes={selectedASRModelCard?.input_types ?? []}
									onTranscribe={handleTranscribe}
									asrRealtime={!!selectedASRModelCard?.realtime}
									realtimeASRConfig={
										selectedASRModel && selectedASRModelCard?.realtime
											? {
													credentialId: selectedASRModel.credential_id,
													model: selectedASRModel.model,
													parameters: selectedASRModel.parameters,
												}
											: null
									}
									asrDisabled={
										asrModelsLoading ||
										!selectedASRModel ||
										!selectedASRModelCard ||
										!agentId ||
										!sessionId ||
										voiceBusy
									}
									asrResetKey={`${agentId ?? ''}:${sessionId ?? ''}:${selectedASRModel?.credential_id ?? ''}:${selectedASRModel?.model ?? ''}`}
									footerSlot={
										subagentHitl.length > 0 ? (
											<SubagentHitlCard
												key={`${subagentHitl[0].worker_session_id}:${subagentHitl[0].reply_id}`}
												entry={subagentHitl[0]}
												onConfirm={(toolCall, confirm, rules) =>
													onSubagentConfirm(
														subagentHitl[0],
														toolCall,
														confirm,
														rules,
													)
												}
											/>
										) : teamHint ? (
											<p className="text-sm text-muted-foreground">
												{t(teamHint)}
											</p>
										) : null
									}
									allowedInputTypes={
										assistantTurnsEnabled
											? [
													...new Set([
														...modelInputTypes,
														'.txt',
														'.md',
														'.csv',
														'.tsv',
														...officeExtensions.map((ext) => '.' + ext),
														'.json',
													]),
												]
											: modelInputTypes
									}
									fileProcessor={async (file) => {
										const block = await prepareChatFile(file);
										if (assistant) draftFiles.current.set(block, file);
										return block;
									}}
								/>
							</div>
						</div>
					</ResizablePanel>
					{dockLayout.length > 0 && (
						<ResizableHandle withHandle className="bg-transparent w-1.5" />
					)}
					<PanelDock layout={dockLayout} panels={panels} onClosePanel={closePanel} />
				</ResizablePanelGroup>
			</main>
			{panelsInSheet && activeSheetPanel && (
				<Sheet open={sheetOpen} onOpenChange={setSheetOpen}>
					<SheetContent
						className="gap-0 data-[side=right]:w-full sm:max-w-md"
						aria-describedby={undefined}
						showCloseButton={false}
					>
						<SheetHeader className="flex-row items-center justify-between gap-2">
							<SheetTitle className="min-w-0 text-sm">
								{panels[activeSheetPanel].title}
							</SheetTitle>
							<div className="flex shrink-0 items-center gap-0.5 @max-xl:[&_button]:px-2">
								{panels[activeSheetPanel].actions}
								<SheetClose asChild>
									<Button
										variant="ghost"
										size="icon-sm"
										aria-label={t('common.close')}
									>
										<X />
									</Button>
								</SheetClose>
							</div>
						</SheetHeader>
						<Tabs
							value={activeSheetPanel}
							onValueChange={(key) => setSelectedSheetPanel(key as PanelKey)}
							className="min-h-0 flex-1 gap-3 px-4 pb-4"
						>
							<div
								className="shrink-0 overflow-x-auto"
								hidden={sheetPanelKeys.length < 2}
							>
								<TabsList>
									{sheetPanelKeys.map((key) => (
										<TabsTrigger key={key} value={key}>
											{panels[key].icon}
											{panels[key].title}
										</TabsTrigger>
									))}
								</TabsList>
							</div>
							{sheetPanelKeys.map((key) => (
								<TabsContent
									key={key}
									value={key}
									className="min-h-0 overflow-y-auto"
								>
									{panels[key].content}
								</TabsContent>
							))}
						</Tabs>
					</SheetContent>
				</Sheet>
			)}
			<SettingsDialog
				models={
					<>
						<div className="flex items-center justify-between gap-2 py-4">
							<span>{t('settings.chatModel')}</span>
							<div className="flex items-center">
								<span className="max-w-40 truncate text-sm text-muted-foreground">
									{selectedModelCard?.label ??
										selectedModel?.model ??
										t('llm-select.placeholder')}
								</span>
								<ModelParametersPopover
									selectedModel={selectedModel}
									modelCard={selectedModelCard}
									onChange={handleParametersChange}
									selectedFallbackModel={selectedFallbackModel}
									onFallbackChange={handleFallbackChange}
									selectedTTSModel={selectedTTSModel}
									onTTSChange={handleTTSChange}
									selectedASRModel={selectedASRModel}
									onASRChange={handleASRChange}
									disabled={configPending || voiceBusy}
								/>
							</div>
						</div>
						<div className="flex items-center justify-between gap-2 py-4">
							<span>{t('settings.voiceModel')}</span>
							<div className="flex min-w-0 items-center">
								<RealtimeModelSelect
									value={selectedRealtimeModel}
									onChange={handleRealtimeModelChange}
									onAddCredential={() => openTab('credentials')}
									disabled={!view || configPending || voiceBusy}
									className="text-muted-foreground hover:text-foreground"
								/>
								<ModelParametersPopover
									selectedModel={selectedRealtimeModel}
									modelCard={selectedRealtimeModelCard}
									onChange={handleRealtimeParametersChange}
									idPrefix="realtime"
									triggerLabel={t('realtime.parameters')}
									disabled={configPending || voiceBusy}
									hideArrayParameters
									excludedEnumValues={REALTIME_EXCLUDED_ENUM_VALUES}
								/>
							</div>
						</div>
					</>
				}
				advanced={
					<div className="space-y-4 pt-3">
						<h3 className="text-sm font-medium">{t('memory.panels')}</h3>
						<div className="grid grid-cols-2 gap-2">
							{(
								[
									['background', t('panel.background.title')],
									['plan', t('panel.plan.title')],
									['mcp', 'MCP'],
									['skill', t('panel.skill.title')],
									['permission', t('panel.permission.title')],
									['knowledge', t('panel.knowledge.title')],
									['memory', t('memory.title')],
									['team', t('common.team')],
								] satisfies [PanelKey, string][]
							)
								.filter(
									([key]) =>
										key !== 'memory' || capabilities.data?.agentic_memory,
								)
								.map(([key, title]) => (
									<Button
										key={key}
										size="sm"
										variant={isPanelOpen(key) ? 'secondary' : 'outline'}
										className="justify-start"
										aria-pressed={isPanelOpen(key)}
										onClick={() => {
											if (panelsInSheet) {
												setPanelLayout((layout) =>
													openPanelInLayout(layout, key),
												);
												setSelectedSheetPanel(key);
												setSettingsOpen(false);
												setSheetOpen(true);
											} else togglePanel(key);
										}}
									>
										{panels[key].icon}
										{title}
									</Button>
								))}
						</div>
					</div>
				}
			/>
		</>
	);
}
