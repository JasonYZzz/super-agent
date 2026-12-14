import {
	type ExternalExecutionResultEvent,
	ReplyFinishedReason,
} from '@agentscope-ai/agentscope/event';
import {
	type ContentBlock,
	type Msg,
	type TextBlock,
	type ToolCallBlock,
} from '@agentscope-ai/agentscope/message';
import { useQueryClient } from '@tanstack/react-query';
import {
	ArrowDownIcon,
	CodeXml,
	FileText,
	FolderTree,
	GitBranch,
	Presentation,
	X,
	TriangleAlert,
} from 'lucide-react';
import React, { useEffect, useMemo, useRef, useState } from 'react';

import { UserPrompt, type EditMessage } from './MessageActions';
import type { GitStatus } from '@/api';
import type { ChatQueueItem } from '@/api/chat';
import { credentialValue, terminal, type PptChoice, type Run } from '@/api/runs';
import pocketPelican from '@/assets/images/pocket-pelican.webp';
import { ASMessageBubble, SteeringMessageBubble } from '@/components/chat/ASMessageBubble.tsx';
import { AssistantTurn } from '@/components/chat/AssistantTurn';
import { ClientToolsMenu } from '@/components/chat/ClientToolsMenu';
import { ConfirmCard } from '@/components/chat/ConfirmCard.tsx';
import { ExternalExecutionCard } from '@/components/chat/ExternalExecutionCard.tsx';
import { FlipCard } from '@/components/chat/FlipCard.tsx';
import { ManualClientToolCard } from '@/components/chat/ManualClientToolCard';
import { QueuedMessages } from '@/components/chat/QueuedMessages.tsx';
import { TextInput } from '@/components/chat/TextInput.tsx';
import { DiffStats } from '@/components/chat/tool-renderers/_shared';
import { WorkingDirectoryDialog } from '@/components/dialog/WorkingDirectoryDialog';
import { WorkspaceReportsDialog } from '@/components/dialog/WorkspaceReportsDialog';
import { OutputRow } from '@/components/projects/ProjectPanel';
import { Alert, AlertAction, AlertDescription, AlertTitle } from '@/components/ui/alert.tsx';
import { Button } from '@/components/ui/button';
import { Marker, MarkerContent } from '@/components/ui/marker';
import {
	MessageScroller,
	MessageScrollerButton,
	MessageScrollerContent,
	MessageScrollerItem,
	MessageScrollerProvider,
	MessageScrollerViewport,
} from '@/components/ui/message-scroller.tsx';
import { Spinner } from '@/components/ui/spinner';
import type { ComposerResources } from '@/hooks/useComposerReferences';
import { useHarnessCapabilities } from '@/hooks/useHarnessCapabilities';
import type { ReplyPhase } from '@/hooks/useMessages';
import { useOutputs, useProjects, receiptPaths } from '@/hooks/useProjects';
import { useTranslation } from '@/i18n/useI18n';
import type { RealtimeASRConfig } from '@/lib/browserRealtimeASRTransport';
import type { RealtimeConnectionState } from '@/lib/browserWebRTCTransport';
import {
	COMPOSER_AS_MESSAGE,
	getClientExternalToolRegistration,
	type ClientExternalToolResult,
} from '@/lib/client-external-tools';
import { getPendingHitlCalls } from '@/lib/pendingToolCalls';
import { cn } from '@/lib/utils';
import {
	emptySelection,
	launcherChoice,
	samplePages,
} from '@/plugins/ppt-master/launcherSelection';
import { StarterGallery } from '@/plugins/ppt-master/StarterGallery';

/** How long a load may run before it is worth showing a spinner. */
const SPINNER_DELAY_MS = 150;

/**
 * A gap this long between two messages gets a marker stamping when the
 * conversation resumed — long enough that it *was* resumed, rather than
 * merely paused to read the last reply.
 */
const TIME_MARKER_GAP_MS = 10 * 60 * 1000;

/** Tools that only carry the completion protocol; their calls are not work the user needs to see. */
const protocolTools = ['answer_question', 'submit_conclusion', 'request_details'];

/** Whether a run's latest reply keeps its closing text once that reply has finished. */
function keepsClosingText(run: Run) {
	if (run.state === 'succeeded')
		// Only when the server says that text is the delivered answer, so it is never shown twice.
		return run.result?.origin === 'reply';
	if (run.state === 'waiting_user') return ['budget', 'stalled'].includes(run.reason ?? '');
	// What exists so far of an unfinished task, or the last output before it failed or was stopped.
	return true;
}

/** Where a reply's closing text starts: after its last tool call, not the narration before it. */
function closingStart(content: ContentBlock[]) {
	return content.reduce(
		(start, block, index) =>
			block.type === 'tool_call' || block.type === 'tool_result' ? index + 1 : start,
		0,
	);
}

function closingText(message: Msg) {
	return message.content
		.slice(closingStart(message.content))
		.filter((b): b is TextBlock => b.type === 'text' && Boolean(b.text.trim()))
		.map((b) => b.text)
		.join('\n')
		.trim();
}

/**
 * Stamp for a resumed conversation. The time alone is enough while the
 * marker and the message above it share a day; once the gap crosses
 * midnight the date has to come with it. Both come from `Intl`, so
 * "Aug 13, 13:03" and "8月13日 13:03" fall out of the active language
 * rather than out of a hand-written pattern per locale.
 */
function markerStamp(at: Date, previous: Date, language: string): string {
	const sameDay = at.toDateString() === previous.toDateString();
	return new Intl.DateTimeFormat(language, {
		...(sameDay ? {} : { month: 'short', day: 'numeric' }),
		hour: '2-digit',
		minute: '2-digit',
		hour12: false,
	}).format(at);
}

interface ChatContentProps {
	onEdit?: EditMessage;
	onPptSend?: (blocks: ContentBlock[], choice: PptChoice) => Promise<void>;
	teamMode: boolean;
	modelControl: React.ReactNode;
	permissionControl: React.ReactNode;
	workspaceMode: 'chat' | 'workspace';
	assistantTurns: Run[];
	assistantTurnsEnabled?: boolean;
	onTurnsChanged: () => void;
	turnsDisconnected: boolean;
	msgs: Msg[];
	/**
	 * Whether the history for the currently selected session is still on
	 * the wire. Takes precedence over {@link msgs}, which still holds the
	 * *previous* session's messages until the fetch effect clears them.
	 */
	loading?: boolean;
	/**
	 * Reply lifecycle phase from ``useMessages`` — forwarded to
	 * ``TextInput`` so it can show a separate Stop action while keeping
	 * Send available for queued turns and coordinate realtime voice.
	 */
	phase: ReplyPhase;
	/** Number of locally submitted user turns waiting to start. */
	queuedCount: number;
	queuedItems: ChatQueueItem[];
	queueReorderDisabled: boolean;
	activeReplyId: string | null;
	disabled: boolean;
	onSend: (content: ContentBlock[]) => Promise<void> | void;
	onUserConfirm: (
		toolCall: ToolCallBlock,
		confirm: boolean,
		replyId: string,
		rules?: ToolCallBlock['suggested_rules'],
	) => Promise<void>;
	onClientExternalToolResult: (
		toolCall: ToolCallBlock,
		result: ClientExternalToolResult,
		replyId: string,
	) => Promise<void>;
	onExternalExecutionResult: (event: ExternalExecutionResultEvent) => Promise<void>;
	autoComplete?: (input: string) => string | null;
	className?: string;
	/** Called when the user clicks the stop button. */
	onInterrupt?: () => void;
	onUpdateQueued: (itemId: string, text: string) => Promise<void>;
	onDeleteQueued: (itemId: string) => Promise<void>;
	onSteerQueued: (itemId: string, replyId: string) => Promise<void>;
	onMoveQueued: (itemId: string, direction: -1 | 1) => Promise<void>;
	onReorderQueued: (itemIds: string[]) => Promise<void>;
	voiceState?: RealtimeConnectionState;
	onVoiceToggle?: () => void;
	voiceDisabled?: boolean;
	/** Audio media types accepted by the selected ASR model. */
	asrInputTypes?: string[];
	/** Transcribes one completed browser recording. */
	onTranscribe?: (file: File) => Promise<string>;
	/** Whether the selected model uses streaming recognition. */
	asrRealtime?: boolean;
	/** Configuration for the realtime ASR browser transport. */
	realtimeASRConfig?: RealtimeASRConfig | null;
	/** Whether speech-to-text recording is unavailable. */
	asrDisabled?: boolean;
	/** Identity used to discard recording state after context changes. */
	asrResetKey?: string;
	/**
	 * Optional content pinned at the bottom of the chat — between the
	 * message scroll area and the text input (e.g. pending subagent HITL
	 * cards on a team leader's view). Rendered below the conversation so
	 * a pending confirmation sits next to the input, where the user is
	 * looking, rather than scrolled off the top.
	 */
	footerSlot?: React.ReactNode;
	/** @see TextInputProps.allowedInputTypes */
	allowedInputTypes: string[];
	/** @see TextInputProps.fileProcessor */
	fileProcessor: (file: File) => Promise<ContentBlock | null>;
	/** Agent owning the open session — drives the directory picker. */
	agentId: string | null;
	/** The open session, whose working directory the picker edits. */
	sessionId: string | null;
	/** Current working directory, relative to the workspace root. */
	cwd: string | null;
	/** Persists a new working directory. */
	onCwdChange: (cwd: string | null) => void | Promise<void>;
	/** Git state of {@link cwd}; `null` hides the branch badge entirely. */
	git?: GitStatus | null;
	/** Re-reads the git state, since nothing polls for it. */
	onRefreshGit?: () => void | Promise<void>;
	workspaceResources: Omit<ComposerResources, 'agentId' | 'sessionId'>;
}

const ChatContentComponent: React.FC<ChatContentProps> = ({
	workspaceMode,
	onEdit,
	msgs,
	assistantTurns,
	assistantTurnsEnabled,
	onPptSend,
	onTurnsChanged,
	turnsDisconnected,
	loading = false,
	phase,
	queuedCount,
	queuedItems,
	queueReorderDisabled,
	activeReplyId,
	disabled,
	onSend,
	onUserConfirm,
	onClientExternalToolResult,
	onExternalExecutionResult,
	autoComplete,
	className,
	onInterrupt,
	onUpdateQueued,
	onDeleteQueued,
	onSteerQueued,
	onMoveQueued,
	onReorderQueued,
	voiceState,
	onVoiceToggle,
	voiceDisabled,
	asrInputTypes,
	onTranscribe,
	asrRealtime,
	realtimeASRConfig,
	asrDisabled,
	asrResetKey,
	footerSlot,
	allowedInputTypes,
	fileProcessor,
	agentId,
	sessionId,
	cwd,
	onCwdChange,
	git,
	onRefreshGit,
	workspaceResources,
	teamMode,
	modelControl,
	permissionControl,
}) => {
	const { t, i18n } = useTranslation();
	const currentRun = assistantTurnsEnabled
		? assistantTurns?.find((r) => !terminal(r.state))
		: undefined;
	const credentialRef = useRef<HTMLInputElement>(null);
	const { data: capabilities } = useHarnessCapabilities();
	const { current: project, query: projectQuery } = useProjects(sessionId);
	const receipts = useMemo(() => receiptPaths(msgs), [msgs]);
	const outputs = useOutputs(agentId, sessionId, false, receipts.size > 0);
	const queryCache = useQueryClient();
	const { refetch: refreshProjects } = projectQuery;
	const receiptKey = Array.from(receipts.keys()).join('|');
	const runVersion = assistantTurns[0]?.state;
	useEffect(() => {
		if (!capabilities?.projects || !sessionId || phase !== 'idle') return;
		void queryCache.invalidateQueries({ queryKey: ['project-outputs'] });
		void queryCache.invalidateQueries({ queryKey: ['project-content'] });
		void refreshProjects();
	}, [
		capabilities?.projects,
		sessionId,
		phase,
		receiptKey,
		queryCache,
		refreshProjects,
		runVersion,
	]);
	function attachments(ids: string[]) {
		return outputs.data?.files
			.filter((f) => !f.run_id && ids.includes(receipts.get(f.path) ?? ''))
			.map((f) => (
				<OutputRow
					key={f.path}
					file={f}
					versions={outputs.data?.files.filter(
						(v) => v.document_id && v.document_id === f.document_id,
					)}
				/>
			));
	}
	const { deferredItems, steeringMessages } = useMemo(() => {
		const deferred: ChatQueueItem[] = [];
		const steering: Array<{ id: string; content: ContentBlock[] }> = [];
		for (const item of queuedItems) {
			if (item.state !== 'steering') {
				deferred.push(item);
				continue;
			}
			const messages = Array.isArray(item.input) ? item.input : [item.input];
			for (const message of messages) {
				steering.push({
					id: `${item.id}:${message.id}`,
					content: message.content,
				});
			}
		}
		return { deferredItems: deferred, steeringMessages: steering };
	}, [queuedItems]);

	// Only a session that finished loading with nothing in it is empty.
	// Treating "no messages yet" as empty would flash the greeting over
	// every session that does have history.
	const isEmpty =
		!loading && !assistantTurns.length && msgs.length === 0 && steeringMessages.length === 0;

	const [pptMode, setPptMode] = useState(false);
	const [pptSelection, setPptSelection] = useState(emptySelection);
	const pptActive = pptMode && isEmpty && !!onPptSend;
	const pptGallerySearch = useRef<HTMLInputElement>(null);
	const currentTemplate = pptSelection.template ?? pptSelection.visual;
	const coverPath = currentTemplate && samplePages(currentTemplate)[0];
	const templateLabel = currentTemplate
		? i18n.language.startsWith('zh')
			? currentTemplate.label
			: currentTemplate.label_en || currentTemplate.id
		: t(pptSelection.free ? 'pptLauncher.free' : 'pptLauncher.unselected');
	const exitPpt = () => {
		setPptMode(false);
		setPptSelection(emptySelection);
	};
	const timeline = useMemo(() => {
		const owned = new Set(assistantTurns.flatMap((r) => r.message_ids));
		const native = msgs
			.filter(
				(m) =>
					!owned.has(m.id) &&
					!assistantTurns.some(
						(r) =>
							!terminal(r.state) &&
							new Date(m.created_at).getTime() >= r.created * 1000,
					),
			)
			.map((message) => ({
				at: new Date(message.created_at).getTime(),
				message,
				run: null as Run | null,
			}));
		return [
			...native,
			...assistantTurns.map((run) => ({ at: run.created * 1000, message: null, run })),
		].sort((a, b) => a.at - b.at);
	}, [assistantTurns, msgs]);

	// A delivered answer at the tail turns the scroll affordance into a labelled
	// "view result" action; with the record folded, the end is the answer.
	const latestRun = timeline.at(-1)?.run;
	const resultReady = latestRun?.state === 'succeeded' && !!latestRun.result;
	const finalReason = msgs.at(-1)?.finished_reason as string | undefined;
	const lengthLimited = finalReason === 'length';
	const replyLimitReached = lengthLimited || finalReason === ReplyFinishedReason.EXCEED_MAX_ITERS;

	// A spinner that appears and vanishes inside a couple of frames reads
	// as a flicker, not as feedback — so hold it back until the load has
	// gone on long enough to be worth reporting. The gap renders blank,
	// which is invisible at this duration.
	const [showSpinner, setShowSpinner] = useState(false);
	const [composerToolsOpen, setComposerToolsOpen] = useState(false);
	useEffect(() => {
		if (!loading) {
			setShowSpinner(false);
			return;
		}
		const timer = setTimeout(() => setShowSpinner(true), SPINNER_DELAY_MS);
		return () => clearTimeout(timer);
	}, [loading]);

	const pendingHitlCalls = useMemo(() => getPendingHitlCalls(msgs), [msgs]);
	const toConfirmedToolCalls = pendingHitlCalls.filter((call) => call.kind === 'confirmation');
	const externalToolCalls = pendingHitlCalls.filter((call) => call.kind === 'external_execution');

	const pendingExternalTool = externalToolCalls[0];
	const pendingExternalToolRegistration = pendingExternalTool
		? getClientExternalToolRegistration(pendingExternalTool.toolCall.name)
		: undefined;
	const PendingExternalToolComponent = pendingExternalToolRegistration?.PendingComponent;
	const isManualClientTool =
		pendingExternalTool?.toolCall.name.startsWith('client__') === true &&
		!PendingExternalToolComponent;
	const acceptsInput =
		Boolean(pendingExternalToolRegistration?.composerResult) &&
		(!pendingExternalToolRegistration?.canCompose ||
			Boolean(
				pendingExternalTool &&
				pendingExternalToolRegistration.canCompose(pendingExternalTool.toolCall),
			));

	const handleSend = async (content: ContentBlock[]) => {
		if (pptActive && onPptSend) {
			await onPptSend(content, launcherChoice(pptSelection));
			exitPpt();
			return;
		}
		const pending = pendingExternalTool;
		if (!pending || !acceptsInput) {
			await onSend(content);
			return;
		}

		const result = pendingExternalToolRegistration?.composerResult?.(content, pending.toolCall);
		// No card is listening by the time of this send: the text is a message after all.
		if (result === COMPOSER_AS_MESSAGE) {
			await onSend(content);
			return;
		}
		if (result === null || result === undefined) return;
		await onClientExternalToolResult(pending.toolCall, result, pending.replyId);
	};

	async function sendSuggestedTask(text: string) {
		const now = new Date().toISOString();
		try {
			await onSend([
				{
					id: crypto.randomUUID(),
					type: 'text',
					text,
					created_at: now,
					finished_at: now,
				},
			]);
		} catch {
			// The send handler reports the failure and leaves the action available.
		}
	}

	// On an empty session the prompt and the input centre together, so every box
	// down to the message list shrinks to its content instead of filling.
	return (
		<div
			data-ppt-library-scroll={pptActive || undefined}
			className={cn(
				'flex flex-col h-full w-full items-center gap-6 px-4 pb-5 sm:px-6 sm:pb-6',
				isEmpty && 'overflow-y-auto justify-center-safe gap-4 py-6 sm:gap-5',
				className,
			)}
		>
			{turnsDisconnected && (
				<p
					role="status"
					className="flex w-full items-center gap-2 rounded-lg border bg-muted/60 px-3 py-2 text-sm text-muted-foreground"
				>
					<Spinner
						aria-hidden="true"
						className="size-4 shrink-0 animate-none motion-safe:animate-spin"
					/>
					{t('run.reconnecting')}
				</p>
			)}
			{loading ? (
				<div className="flex flex-1 w-full items-center justify-center">
					{showSpinner ? <Spinner className="size-5 text-muted-foreground" /> : null}
				</div>
			) : isEmpty ? (
				<div className="chat-empty flex shrink-0 items-center justify-center gap-3 sm:gap-4">
					<img
						src={pocketPelican}
						alt=""
						width={48}
						height={48}
						className="size-10 rounded-[14px] sm:size-12"
					/>
					<h1 className="chat-greeting">
						{teamMode ? t('teamReview.chip') : t('chat.greeting')}
					</h1>
				</div>
			) : (
				<MessageScrollerProvider autoScroll={true} defaultScrollPosition={'end'}>
					<MessageScroller className="chat-stream">
						<MessageScrollerViewport>
							<MessageScrollerContent className="gap-8 pt-5 pb-8">
								{timeline.map(({ message, run }, index) => {
									if (run) {
										const replies = msgs.filter(
											(m) =>
												m.role === 'assistant' &&
												run.message_ids.includes(m.id),
										);
										const last = replies.at(-1);
										// A delivered answer that is the reply's own text stays where it streamed.
										const answered =
											run.result?.origin === 'reply' &&
											last?.finished_at != null &&
											Boolean(closingText(last));
										const activityBlocks = replies.flatMap((m, position) => {
											const finished = m.finished_at != null;
											const keepText = finished
												? position === replies.length - 1 &&
													keepsClosingText(run)
												: !terminal(run.state);
											const from = closingStart(m.content);
											return m.content.filter(
												(b, i) =>
													(b.type === 'thinking' &&
														(finished || terminal(run.state))) ||
													(terminal(run.state) &&
														(b.type === 'tool_call' ||
															b.type === 'tool_result') &&
														!protocolTools.includes(b.name)) ||
													(b.type === 'text' &&
														Boolean(b.text.trim()) &&
														!(keepText && (!finished || i >= from))),
											);
										});
										return (
											<MessageScrollerItem key={run.id} messageId={run.id}>
												<AssistantTurn
													onEdit={onEdit}
													credentialRef={credentialRef}
													run={run}
													refresh={onTurnsChanged}
													answered={answered}
													activityBlocks={activityBlocks}
												>
													{replies.map((m, position) => {
														const finished = m.finished_at != null;
														// A finished reply keeps only its closing text, and only while it is the
														// run's latest output: a task's answer, or what exists so far of one.
														const keepText = finished
															? position === replies.length - 1 &&
																keepsClosingText(run)
															: !terminal(run.state);
														const from = closingStart(m.content);
														const content = m.content.filter(
															(b, i) =>
																b.type === 'data' ||
																(b.type === 'thinking' &&
																	!finished &&
																	!terminal(run.state)) ||
																(b.type === 'text' &&
																	keepText &&
																	(!finished || i >= from)) ||
																(!terminal(run.state) &&
																	(b.type === 'tool_call' ||
																		b.type === 'tool_result') &&
																	!protocolTools.includes(
																		b.name,
																	)),
														);
														return content.length ? (
															answered &&
															position === replies.length - 1 ? (
																<div key={m.id} className="min-w-0">
																	<ASMessageBubble
																		hideUsage
																		sourceRun={run}
																		sourceBlocks={
																			activityBlocks
																		}
																		message={{ ...m, content }}
																		onUserConfirm={
																			onUserConfirm
																		}
																	/>
																</div>
															) : (
																<ASMessageBubble
																	key={m.id}
																	message={{ ...m, content }}
																	onUserConfirm={onUserConfirm}
																/>
															)
														) : null;
													})}
												</AssistantTurn>
												{attachments(run.message_ids)}
											</MessageScrollerItem>
										);
									}
									if (!message) return null;
									const previous = timeline[index - 1]?.message;
									const at = new Date(message.created_at);
									const previousAt = previous
										? new Date(previous.finished_at ?? previous.created_at)
										: at;
									return (
										<MessageScrollerItem
											key={message.id}
											messageId={message.id}
										>
											{at.getTime() - previousAt.getTime() >
												TIME_MARKER_GAP_MS && (
												<Marker
													variant="separator"
													className="mb-6 font-mono text-xs"
												>
													<MarkerContent>
														{markerStamp(at, previousAt, i18n.language)}
													</MarkerContent>
												</Marker>
											)}
											{message.role === 'user' &&
											message.content.every((b) => b.type === 'text') ? (
												<UserPrompt
													messageId={message.id}
													text={message.content
														.map((b) => b.text)
														.join('\n\n')}
													onEdit={onEdit}
												/>
											) : (
												<ASMessageBubble
													foldCompleted
													message={message}
													onUserConfirm={onUserConfirm}
												/>
											)}
											{attachments([message.id])}
										</MessageScrollerItem>
									);
								})}
								{steeringMessages.map((message) => (
									<MessageScrollerItem
										key={message.id}
										messageId={`steering:${message.id}`}
									>
										<SteeringMessageBubble
											blocks={message.content}
											status="steering"
										/>
									</MessageScrollerItem>
								))}
								{!assistantTurns.some((r) =>
									r.message_ids.includes(msgs.at(-1)?.id ?? ''),
								) &&
									msgs.length > 0 &&
									replyLimitReached &&
									phase === 'idle' && (
										<Alert
											variant={'default'}
											className="border-semantic-warning/30 bg-semantic-warning/10 text-semantic-warning"
										>
											<TriangleAlert />
											<AlertTitle>
												{t(
													lengthLimited
														? 'chat.lengthExceeded.title'
														: 'chat.maxItersExceeded.title',
												)}
											</AlertTitle>
											<AlertDescription>
												{t(
													lengthLimited
														? 'chat.lengthExceeded.description'
														: 'chat.maxItersExceeded.description',
												)}
											</AlertDescription>
											<AlertAction>
												<Button
													size={'xs'}
													onClick={() =>
														void sendSuggestedTask(
															t('chat.maxItersExceeded.continue'),
														)
													}
												>
													{t('chat.maxItersExceeded.continue')}
												</Button>
											</AlertAction>
										</Alert>
									)}
							</MessageScrollerContent>
						</MessageScrollerViewport>
						<MessageScrollerButton
							className="rounded-full"
							size={resultReady ? 'sm' : 'icon-sm'}
						>
							{resultReady ? (
								<>
									<ArrowDownIcon />
									{t('run.viewResult')}
								</>
							) : undefined}
						</MessageScrollerButton>
					</MessageScroller>
				</MessageScrollerProvider>
			)}

			{loading ? null : (
				<div className="relative min-w-full max-w-full w-full">
					<FlipCard
						visible={
							toConfirmedToolCalls.length > 0 ||
							externalToolCalls.length > 0 ||
							footerSlot !== null
						}
						className="absolute bottom-full left-0 right-0 mb-2 z-50"
					>
						{toConfirmedToolCalls.length > 0 ? (
							<ConfirmCard
								key={`${toConfirmedToolCalls[0].replyId}:${toConfirmedToolCalls[0].toolCall.id}`}
								toolCall={toConfirmedToolCalls[0].toolCall}
								onUserConfirm={(confirm, rules) =>
									onUserConfirm(
										toConfirmedToolCalls[0].toolCall,
										confirm,
										toConfirmedToolCalls[0].replyId,
										rules,
									)
								}
							/>
						) : pendingExternalTool ? (
							PendingExternalToolComponent ? (
								<PendingExternalToolComponent
									key={`${pendingExternalTool.replyId}:${pendingExternalTool.toolCall.id}`}
									toolCall={pendingExternalTool.toolCall}
									session={
										agentId && sessionId
											? {
													agentId,
													sessionId,
													replyId: pendingExternalTool.replyId,
												}
											: undefined
									}
									onSubmit={(result) =>
										onClientExternalToolResult(
											pendingExternalTool.toolCall,
											result,
											pendingExternalTool.replyId,
										)
									}
									onCancel={onInterrupt}
									cancelling={phase === 'interrupting'}
								/>
							) : isManualClientTool ? (
								<ManualClientToolCard
									key={`${pendingExternalTool.replyId}:${pendingExternalTool.toolCall.id}`}
									toolCall={pendingExternalTool.toolCall}
									onSubmit={(result) =>
										onClientExternalToolResult(
											pendingExternalTool.toolCall,
											result,
											pendingExternalTool.replyId,
										)
									}
									onCancel={onInterrupt}
									cancelling={phase === 'interrupting'}
								/>
							) : (
								<ExternalExecutionCard
									key={`${pendingExternalTool.replyId}:${pendingExternalTool.toolCall.id}`}
									replyId={pendingExternalTool.replyId}
									toolCall={pendingExternalTool.toolCall}
									onResult={onExternalExecutionResult}
								/>
							)
						) : (
							footerSlot
						)}
					</FlipCard>
					<QueuedMessages
						items={deferredItems}
						reorderDisabled={queueReorderDisabled}
						activeReplyId={activeReplyId}
						onUpdate={onUpdateQueued}
						onDelete={onDeleteQueued}
						onSteer={onSteerQueued}
						onMove={onMoveQueued}
						onReorder={onReorderQueued}
					/>
					{/*
				    The composer stays anchored as the empty state becomes a message stream.


				    */}
					<TextInput
						run={acceptsInput ? undefined : currentRun}
						placeholder={pptActive ? t('pptLauncher.topic') : undefined}
						topicAccessory={
							pptActive && (
								<button
									type="button"
									className="ppt-topic-template"
									aria-label={t('pptLauncher.chooseTemplate', {
										name: templateLabel,
									})}
									title={templateLabel}
									onClick={() => pptGallerySearch.current?.focus()}
								>
									{coverPath && <img alt="" src={coverPath} />}
									<span>{templateLabel}</span>
								</button>
							)
						}
						modeControl={
							pptActive && (
								<Button
									type="button"
									variant="ghost"
									size="sm"
									onClick={exitPpt}
									aria-label={t('pptLauncher.exit')}
								>
									<Presentation /> PPT <X />
								</Button>
							)
						}
						modelControl={modelControl}
						permissionControl={permissionControl}
						key={JSON.stringify([agentId, sessionId])}
						className="min-w-full max-w-full w-full"
						onOpenTools={
							workspaceMode === 'chat' && !composerToolsOpen
								? () => setComposerToolsOpen(true)
								: undefined
						}
						onSend={handleSend}
						redirectCredential={(text) => {
							const field = credentialRef.current;
							if (!field?.dataset.credential) return false;
							const value = credentialValue(text, field.dataset.credential);
							if (value === undefined) return false;
							field.value = value;
							field.focus();
							return true;
						}}
						disabled={disabled}
						autoComplete={autoComplete}
						allowedInputTypes={acceptsInput ? [] : allowedInputTypes}
						fileProcessor={fileProcessor}
						phase={phase}
						acceptsInput={acceptsInput}
						queuedCount={queuedCount}
						onInterrupt={onInterrupt}
						voiceState={voiceState}
						onVoiceToggle={onVoiceToggle}
						voiceDisabled={voiceDisabled}
						asrInputTypes={asrInputTypes}
						onTranscribe={onTranscribe}
						asrRealtime={asrRealtime}
						realtimeASRConfig={realtimeASRConfig}
						asrDisabled={asrDisabled}
						asrResetKey={asrResetKey}
						resources={
							agentId && sessionId && capabilities?.composer_references
								? { agentId, sessionId, ...workspaceResources }
								: undefined
						}
						headerSlot={() => {
							if (workspaceMode === 'chat' && !composerToolsOpen) return null;
							return (
								<div className="flex w-full flex-wrap items-center justify-between px-2 py-1 text-sm text-muted-foreground">
									<div className="flex min-w-0 items-center gap-1.5">
										{!project && (
											<WorkingDirectoryDialog
												disabled={capabilities === undefined}
												agentId={agentId}
												sessionId={sessionId}
												value={cwd}
												onChange={onCwdChange}
											/>
										)}
										{capabilities?.workspace_exports && (
											<WorkspaceReportsDialog
												key={sessionId}
												agentId={agentId}
												sessionId={sessionId}
											/>
										)}
									</div>
									<div className="flex items-center gap-1.5">
										<ClientToolsMenu agentId={agentId} sessionId={sessionId} />
										{git && (
											<Button
												className="font-mono"
												variant="secondary"
												size="sm"
												onClick={() => void onRefreshGit?.()}
												title={t('workdir.gitTooltip', {
													staged: git.staged,
													unstaged: git.unstaged,
													untracked: git.untracked,
												})}
											>
												<GitBranch />
												{/* A detached HEAD has no branch to name, so
												    fall back to the commit it sits on. The
												    server sends no git at all when it has
												    neither. */}
												{git.branch ?? git.head?.slice(0, 7)}
												{git.ahead !== null && git.ahead > 0 && (
													<span className="text-xs">↑{git.ahead}</span>
												)}
												{git.behind !== null && git.behind > 0 && (
													<span className="text-xs">↓{git.behind}</span>
												)}
												{/* Renders nothing when both are zero, so a
												    clean tree shows just the branch. */}
												<DiffStats
													className="text-xs font-mono"
													insertions={git.insertions}
													deletions={git.deletions}
												/>
											</Button>
										)}
										{workspaceMode === 'chat' && (
											<Button
												variant="ghost"
												size="sm"
												className="text-muted-foreground"
												onClick={() => setComposerToolsOpen(false)}
											>
												{t('chat.hideComposerTools')}
											</Button>
										)}
									</div>
								</div>
							);
						}}
					/>
				</div>
			)}
			{pptActive && (
				<StarterGallery
					searchRef={pptGallerySearch}
					selected={pptSelection}
					onSelect={setPptSelection}
				/>
			)}
			{isEmpty && !teamMode && !pptActive && (
				<div className="flex w-full shrink-0 flex-wrap items-center justify-center gap-x-2 gap-y-2">
					{onPptSend && (
						<button
							type="button"
							className="chat-shortcut"
							onClick={() => {
								setPptMode(true);
								document.getElementById('chat-message-input')?.focus();
							}}
						>
							<Presentation aria-hidden="true" />
							PPT
						</button>
					)}
					{[
						{ icon: CodeXml, label: t('chat.startApi'), task: t('chat.exampleTask1') },
						{
							icon: FolderTree,
							label: t('chat.startCode'),
							task: t('chat.exampleTask2'),
						},
						{
							icon: FileText,
							label: t('chat.startReport'),
							task: t('chat.exampleTask3'),
						},
					].map(({ icon: Icon, label, task }) => (
						<button
							key={label}
							type="button"
							title={task}
							className="chat-shortcut"
							disabled={disabled}
							onClick={() => void sendSuggestedTask(task)}
						>
							<Icon aria-hidden="true" />
							{label}
						</button>
					))}
				</div>
			)}
		</div>
	);
};

export const ChatContent = React.memo(ChatContentComponent);
