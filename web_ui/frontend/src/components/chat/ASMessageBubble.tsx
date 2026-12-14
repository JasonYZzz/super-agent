import { ReplyFinishedReason } from '@agentscope-ai/agentscope/event';
import type {
	ContentBlock,
	DataBlock,
	HintBlock,
	Msg,
	TextBlock,
	ThinkingBlock,
	ToolCallBlock,
	ToolResultBlock,
} from '@agentscope-ai/agentscope/message';
import {
	ChevronRight,
	CirclePlay,
	CornerDownRight,
	FileText,
	FileVideo2,
	Loader2,
	TriangleAlert,
} from 'lucide-react';
import * as mime from 'mime-types';
import { memo, useEffect, useRef, useState } from 'react';

import { AnswerSources } from './AnswerSources';
import { CopyButton } from './MessageActions';
import { TimelineStage, type TimelineStageKind } from './TimelineStage';
import { renderToolCall } from './tool-renderers';
import { countDiffStats, DiffStats, getResultDiff } from './tool-renderers/_shared';
import type { TFunction, ToolCallWithResult } from './tool-renderers/types';
import type { Run } from '@/api/runs';
import { Markdown } from '@/components/markdown';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import {
	Attachment,
	AttachmentContent,
	AttachmentDescription,
	AttachmentGroup,
	AttachmentMedia,
	AttachmentTitle,
} from '@/components/ui/attachment.tsx';
import { Bubble, BubbleContent } from '@/components/ui/bubble.tsx';
import {
	Collapsible,
	CollapsibleContent,
	CollapsibleTrigger,
} from '@/components/ui/collapsible.tsx';
import { Message, MessageFooter, MessageContent } from '@/components/ui/message';
import { useAudioBlock, useReplayController } from '@/context/AudioContext';
import { useTranslation } from '@/i18n/useI18n';
import { cn } from '@/lib/utils';
import { formatTime } from '@/utils/common';
import 'streamdown/styles.css';

/**
 * A run of *consecutive* tool calls (of any name) collapsed into a single
 * container, each call paired to its result. The one aggregated summary/fold
 * renders here; every call inside is dispatched to its dedicated per-tool
 * renderer via `renderToolCall`.
 */
interface ToolCallGroupBlock {
	type: 'tool_call_group';
	calls: ToolCallWithResult[];
	created_at?: string;
	finished_at?: string;
}

/** Consecutive finished thinking blocks folded into one disclosure. */
interface ThinkingGroupBlock {
	type: 'thinking_group';
	blocks: ThinkingBlock[];
}

type ExtendedContentBlock = ContentBlock | ToolCallGroupBlock | ThinkingGroupBlock;

const STEERING_HINT_SOURCE = 'chat_input_steering';

const isSteeringHint = (block: ExtendedContentBlock): block is HintBlock =>
	block.type === 'hint' && block.source === STEERING_HINT_SOURCE;

const getHintItems = (block: HintBlock): (TextBlock | DataBlock)[] =>
	typeof block.hint === 'string'
		? [
				{
					type: 'text',
					id: `${block.id}-text`,
					text: block.hint,
					created_at: block.created_at,
				},
			]
		: block.hint;

interface SteeringMessageBubbleProps {
	blocks: ContentBlock[];
	status: 'steering' | 'steered';
}

/** User-facing projection of a prompt steering the active reply. */
export function SteeringMessageBubble({ blocks, status }: SteeringMessageBubbleProps) {
	const { t } = useTranslation();
	return (
		<div className="flex w-full flex-col items-end gap-1">
			<Bubble align="end" variant="muted">
				<BubbleContent className="flex flex-col gap-2">
					{blocks.map((block) => (
						<ASBlock block={block} key={block.id} />
					))}
				</BubbleContent>
			</Bubble>
			<div
				className="flex items-center gap-1 px-1 text-xs text-muted-foreground"
				role="status"
				aria-live="polite"
			>
				{status === 'steering' ? (
					<Loader2 className="size-3 animate-spin" aria-hidden="true" />
				) : (
					<CornerDownRight className="size-3" aria-hidden="true" />
				)}
				<span>
					{status === 'steering'
						? t('chatQueue.stateSteering')
						: t('chatQueue.stateSteered')}
				</span>
			</div>
		</div>
	);
}

/**
 * Pair every tool_call with its tool_result (by id) and collect *consecutive*
 * tool calls into a single `tool_call_group`, regardless of tool name — so a
 * run like `[Read, Read, Edit, some_mcp_tool]` becomes one collapsible
 * container. Non-tool blocks (text, thinking, data, ...) break the run and
 * pass through unchanged at their original position.
 *
 * Results may arrive after their calls — concurrent tool use lays content out
 * as `[call_A, call_B, result_A, result_B]` — so calls are paired by id in a
 * first pass before the run is assembled.
 */
function groupToolCalls(content: ContentBlock[]): ExtendedContentBlock[] {
	// Pass 1: pair calls ↔ results by id; remember non-tool blocks in order.
	const callMap = new Map<string, ToolCallWithResult>();
	const orphanResults: ToolResultBlock[] = [];
	const ordering: Array<{ type: 'tool'; id: string } | { type: 'other'; block: ContentBlock }> =
		[];

	for (const block of content) {
		if (block.type === 'tool_call') {
			callMap.set(block.id, { call: block });
			ordering.push({ type: 'tool', id: block.id });
		} else if (block.type === 'tool_result') {
			const matching = callMap.get(block.id);
			if (matching) matching.result = block;
			else orphanResults.push(block);
		} else {
			ordering.push({ type: 'other', block });
		}
	}

	// Pass 2: walk the ordering, accumulating consecutive calls into one group
	// and consecutive finished thinking blocks into another. A live thinking
	// block stays solo so its ticking header keeps rendering in place.
	const result: ExtendedContentBlock[] = [];
	let current: ToolCallWithResult[] = [];
	let thinking: ThinkingBlock[] = [];
	const flush = () => {
		if (current.length === 0) return;
		result.push({ type: 'tool_call_group', calls: current });
		current = [];
	};
	const flushThinking = () => {
		if (thinking.length === 0) return;
		if (thinking.length === 1) result.push(thinking[0]);
		else result.push({ type: 'thinking_group', blocks: thinking });
		thinking = [];
	};

	for (const item of ordering) {
		if (item.type === 'other') {
			if (item.block.type === 'thinking' && item.block.finished_at) {
				flush();
				thinking.push(item.block);
				continue;
			}
			flush();
			flushThinking();
			result.push(item.block);
		} else {
			flushThinking();
			const entry = callMap.get(item.id);
			if (entry) current.push(entry);
		}
	}
	flush();
	flushThinking();

	// Orphan results (no matching call) — surface each as its own group.
	for (const block of orphanResults) {
		result.push({
			type: 'tool_call_group',
			calls: [
				{
					call: {
						type: 'tool_call',
						id: block.id,
						name: block.name,
						input: '',
						state: 'finished' as const,
						created_at: block.created_at,
						finished_at: block.finished_at,
					},
					result: block,
				},
			],
		});
	}

	return result;
}

export function ActivityBlocks({ blocks }: { blocks: ContentBlock[] }) {
	return groupToolCalls(blocks).map((block, index) => <ASBlock key={index} block={block} />);
}

export function ActivityDuration({ blocks, elapsed }: { blocks: ContentBlock[]; elapsed: number }) {
	const { t } = useTranslation();
	const thinking = blocks.reduce(
		(sum, block) =>
			sum + (block.type === 'thinking' && block.finished_at ? thinkingDuration(block, 0) : 0),
		0,
	);
	return (
		<span>
			{t(thinking > 0 ? 'run.thoughtFor' : 'run.elapsed', {
				duration: formatTime(thinking || Math.max(0, elapsed)),
			})}
		</span>
	);
}

const AUDIO_WAVE_LINES: Array<{ x: number; y1: number; y2: number }> = [
	{ x: 2, y1: 10, y2: 13 },
	{ x: 6, y1: 6, y2: 17 },
	{ x: 10, y1: 3, y2: 21 },
	{ x: 14, y1: 8, y2: 15 },
	{ x: 18, y1: 5, y2: 18 },
	{ x: 22, y1: 10, y2: 13 },
];

function AudioWave({ isPlaying = true, className }: { isPlaying?: boolean; className?: string }) {
	return (
		<>
			{isPlaying && (
				<style>{`
					@keyframes audioWave {
						0%, 100% { transform: scaleY(1); }
						50%      { transform: scaleY(0.3); }
					}
				`}</style>
			)}
			<svg
				xmlns="http://www.w3.org/2000/svg"
				width="24"
				height="24"
				viewBox="0 0 24 24"
				fill="none"
				stroke="currentColor"
				strokeWidth={2}
				strokeLinecap="round"
				strokeLinejoin="round"
				className={className}
			>
				{AUDIO_WAVE_LINES.map(({ x, y1, y2 }, i) => (
					<line
						key={x}
						x1={x}
						x2={x}
						y1={y1}
						y2={y2}
						style={{
							transformOrigin: `${x}px 12px`,
							animation: isPlaying
								? `audioWave 0.8s ease-in-out ${i * 0.12}s infinite`
								: 'none',
						}}
					/>
				))}
			</svg>
		</>
	);
}

/**
 * Inline audio control rendered *inside* the time/usage Badge so the play
 * icon visually merges into the same chip rather than floating as its own
 * pill.
 */
function AudioInlineControl({ block }: { block: DataBlock }) {
	const { t } = useTranslation();
	const audioState = useAudioBlock(block.id);
	const replayController = useReplayController();
	const audioRef = useRef<HTMLAudioElement | null>(null);
	const [isPlaying, setIsPlaying] = useState(false);

	const isStreaming = audioState?.status === 'streaming';

	// Don't build the giant base64 data URL while bytes are still streaming —
	// it would re-allocate on every DATA_BLOCK_DELTA. Live playback during
	// that window is handled by the manager's WavStreamPlayer; we only need
	// `src` for replay after the stream ends (or for historical messages).
	let src: string | null = null;
	if (!isStreaming) {
		if (audioState?.url) {
			src = audioState.url;
		} else if (block.source.type === 'url') {
			src = block.source.url;
		} else if (block.source.type === 'base64' && block.source.data) {
			src = `data:${block.source.media_type};base64,${block.source.data}`;
		}
	}

	// Reset the hidden <audio> when the source URL changes (e.g. streaming
	// just transitioned to a Blob URL). Without an explicit load() some
	// browsers keep the previous (or empty) source bound to the element.
	useEffect(() => {
		const el = audioRef.current;
		if (!el || !src) return;
		setIsPlaying(false);
		el.load();
	}, [src]);

	// Pause when a newer reply interrupts this block's playback.
	const interruptCount = audioState?.interruptCount ?? 0;
	useEffect(() => {
		if (interruptCount === 0) return;
		const el = audioRef.current;
		if (el && !el.paused) {
			el.pause();
		}
	}, [interruptCount]);

	if (isStreaming) {
		return <AudioWave isPlaying className="ml-1" />;
	}

	if (!src) return null;

	const toggle = async () => {
		const el = audioRef.current;
		if (!el) return;
		if (el.paused) {
			replayController?.play(el);
			try {
				await el.play();
			} catch (err) {
				console.error('Audio playback failed', err);
			}
		} else {
			el.pause();
			replayController?.stop();
		}
	};

	return (
		<>
			<button
				type="button"
				onClick={toggle}
				aria-label={
					isPlaying ? t('messageBubble.pauseAudio') : t('messageBubble.playAudio')
				}
				className="ml-1 inline-flex cursor-pointer items-center transition-opacity hover:opacity-70"
			>
				{isPlaying ? (
					<AudioWave isPlaying className="size-3" />
				) : (
					<CirclePlay className="size-3" />
				)}
			</button>
			<audio
				ref={audioRef}
				src={src}
				preload="auto"
				onPlay={() => setIsPlaying(true)}
				onPause={() => setIsPlaying(false)}
				onEnded={() => setIsPlaying(false)}
			/>
		</>
	);
}

const MCP_TOOL_PREFIX = 'mcp__';

// Task-management tools are all surfaced under one "updated todos" summary.
const TODO_TOOLS = new Set(['TaskGet', 'TaskUpdate', 'TaskList', 'TaskCreate']);

/**
 * Bucket a group's calls into per-category counts and total inserted/deleted
 * lines (from Edit/Write result diffs), then build the localized collapsible
 * title. Categories are appended in a fixed order — Bash, Read, Edit/Write,
 * Search (Grep/Glob), Todo, MCP — each omitted when its count is zero. If
 * nothing matches a known category, a generic "called N tools" fallback is used.
 */
function summarizeToolGroup(calls: ToolCallWithResult[], t: TFunction) {
	let nBash = 0;
	let nRead = 0;
	let nEdit = 0;
	let nSearch = 0;
	let nTodo = 0;
	let nMCP = 0;
	let insertions = 0;
	let deletions = 0;

	for (const { call, result } of calls) {
		const name = call.name;
		if (name === 'Bash') {
			nBash += 1;
		} else if (name === 'Read') {
			nRead += 1;
		} else if (name === 'Edit' || name === 'Write') {
			nEdit += 1;
			// Sum the real +/- line changes from the backend-provided diff.
			const diff = result ? getResultDiff(result) : undefined;
			if (diff) {
				const stats = countDiffStats(diff);
				insertions += stats.insertions;
				deletions += stats.deletions;
			}
		} else if (name === 'Grep' || name === 'Glob') {
			nSearch += 1;
		} else if (TODO_TOOLS.has(name)) {
			nTodo += 1;
		} else if (name.startsWith(MCP_TOOL_PREFIX)) {
			nMCP += 1;
		}
	}

	const parts: string[] = [];
	if (nBash > 0) parts.push(t('tool.summary.bash', { count: nBash }));
	if (nRead > 0) parts.push(t('tool.summary.read', { count: nRead }));
	if (nEdit > 0) parts.push(t('tool.summary.edit', { count: nEdit }));
	if (nSearch > 0) parts.push(t('tool.summary.search', { count: nSearch }));
	if (nTodo > 0) parts.push(t('tool.summary.todo', { count: nTodo }));
	if (nMCP > 0) parts.push(t('tool.summary.mcp', { count: nMCP }));

	const joined =
		parts.length > 0
			? parts.join(t('tool.summary.separator'))
			: t('tool.summary.fallback', { count: calls.length });
	// Sentence-case only the very first letter (each i18n part is lower-cased
	// so commas don't introduce mid-sentence capitals in English; a no-op for
	// scripts without letter case such as Chinese).
	const title = joined.length > 0 ? joined[0].toUpperCase() + joined.slice(1) : joined;

	return { title, insertions, deletions };
}

interface MessageBubbleProps {
	sourceRun?: Run;
	sourceBlocks?: ContentBlock[];
	hideUsage?: boolean;
	foldCompleted?: boolean;
	message: Msg;
	onUserConfirm: (
		toolCallBlock: ToolCallBlock,
		confirm: boolean,
		replyId: string,
		rules?: ToolCallBlock['suggested_rules'],
	) => void;
}

/**
 * A message bubble component that displays a chat message.
 *
 * Running state is derived from `message.finished_at`: a missing or null
 * `finished_at` means the agent is still producing this reply. The bottom
 * status row shows a single left-aligned badge laid out as
 * `[state-icon] [duration] [↑in ↓out]`:
 *   - State icon: spinning `Loader2` while running, static `CheckCircle`
 *     once finished.
 *   - Duration is `now - created_at` while running (ticking each second),
 *     `finished_at - created_at` once complete.
 *   - Token counts only appear once `usage` is populated with non-zero
 *     values — typically after the message finishes.
 *
 * When `content` is empty and the message is still running, the bubble
 * body is omitted entirely so only the bottom status row renders.
 */
function ASMessageBubbleComponent({
	message,
	hideUsage,
	foldCompleted,
	sourceRun,
	sourceBlocks,
}: MessageBubbleProps) {
	const isUser = message.role === 'user';
	const { t } = useTranslation();

	const isRunning = !message.finished_at;
	const hasUsage =
		!!message.usage &&
		((message.usage.input_tokens ?? 0) > 0 || (message.usage.output_tokens ?? 0) > 0);

	// Tick once per second while running so the elapsed time updates live.
	const [now, setNow] = useState(() => Date.now());
	useEffect(() => {
		if (!isRunning) return;
		const id = setInterval(() => setNow(Date.now()), 1000);
		return () => clearInterval(id);
	}, [isRunning]);

	// Audio data blocks are rendered in the footer;
	// For role="user" messages, the data blocks are rendered as attachments in the
	// footer, while for role="assistant" messages, the data is rendered in its
	// original position
	const audioBlocks = message.content.filter(
		(b): b is DataBlock => b.type === 'data' && b.source.media_type.split('/')[0] === 'audio',
	);

	const fold = foldCompleted && !isUser && !isRunning;
	const lastTool = fold
		? message.content.reduce(
				(last, block, index) =>
					block.type === 'tool_call' || block.type === 'tool_result' ? index : last,
				-1,
			)
		: -1;
	const inTrace = (block: ContentBlock, index: number) =>
		fold && (block.type === 'thinking' || (index <= lastTool && block.type !== 'data'));
	const trace = message.content.filter(inTrace);
	const visible = message.content.filter((block, index) => !inTrace(block, index));
	const blocks = groupToolCalls(visible);

	// What the copy button hands over — the prose of the message, without
	// the tool calls and attachments around it.
	const plainText = visible
		.filter((b): b is TextBlock => b.type === 'text')
		.map((b) => b.text)
		.join('\n\n');

	const startMs = new Date(message.created_at).getTime();
	const endMs = isRunning ? now : new Date(message.finished_at!).getTime();
	const elapsedSeconds = Math.max(0, (endMs - startMs) / 1000);
	const elapsedText = formatTime(elapsedSeconds);

	return (
		<Message align={isUser ? 'end' : 'start'} data-role={message.role}>
			<MessageContent>
				{trace.length > 0 && (
					<details className="text-sm text-muted-foreground" data-message-activity>
						<summary className="cursor-pointer py-2">
							<ActivityDuration blocks={trace} elapsed={elapsedSeconds} />
						</summary>
						<ActivityBlocks blocks={trace} />
					</details>
				)}
				{blocks
					.filter((block) => block.type !== 'data')
					.map((block, index) =>
						isSteeringHint(block) ? (
							<SteeringMessageBubble
								blocks={getHintItems(block)}
								status="steered"
								key={block.id}
							/>
						) : (
							<Bubble key={index} variant={isUser ? 'muted' : 'ghost'}>
								<BubbleContent>
									<ASBlock block={block} />
								</BubbleContent>
							</Bubble>
						),
					)}
				{message.finished_reason === ReplyFinishedReason.ERROR && (
					<Alert
						variant="destructive"
						className="m-2 w-[calc(100%-1rem)] border-destructive/30 bg-destructive/10 text-destructive"
					>
						<TriangleAlert />
						<AlertTitle>{t('messageBubble.error.title')}</AlertTitle>
						<AlertDescription>
							{t(`messageBubble.error.${message.error?.type ?? 'unknown'}`, {
								defaultValue:
									message.error?.message ?? t('messageBubble.error.unknown'),
							})}
						</AlertDescription>
					</Alert>
				)}
				<AttachmentGroup className="max-w-full">
					{blocks
						.filter((block) => block.type === 'data')
						.map((block, index) => (
							<ASBlock block={block} key={index} />
						))}
				</AttachmentGroup>
				{message.role === 'user' ? (
					plainText && (
						<MessageFooter>
							<CopyButton text={plainText} />
						</MessageFooter>
					)
				) : (
					<MessageFooter className="gap-2 font-normal">
						{isRunning ? (
							<span
								className="inline-flex items-center gap-1.5 text-muted-foreground"
								role="status"
							>
								<Loader2 className="size-3 animate-spin" aria-hidden="true" />
								{t('messageBubble.running')} · {elapsedText}
							</span>
						) : hasUsage && !hideUsage && !trace.length ? (
							<details className="group/usage text-muted-foreground">
								<summary className="inline-flex cursor-pointer list-none items-center gap-1 rounded-sm focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
									{elapsedText}
									<span className="sr-only">
										{t('messageBubble.usageDetails')}
									</span>
									<ChevronRight
										aria-hidden="true"
										className="size-3 group-open/usage:rotate-90"
									/>
								</summary>
								<p className="mt-1 tabular-nums">
									{t('messageBubble.usage', {
										input: message.usage?.input_tokens ?? 0,
										output: message.usage?.output_tokens ?? 0,
									})}
								</p>
							</details>
						) : null}
						{audioBlocks.map((block) => (
							<AudioInlineControl key={block.id} block={block} />
						))}
						<div className="flex items-center">
							{plainText && <CopyButton text={plainText} />}
							{!isRunning && (foldCompleted || sourceRun) && (
								<AnswerSources
									text={plainText}
									blocks={sourceBlocks ?? message.content}
									run={sourceRun}
								/>
							)}
						</div>
					</MessageFooter>
				)}
			</MessageContent>
		</Message>
	);
}

/**
 * Memoised: a streaming reply publishes a new `Msg` object on every delta
 * (see ``useMessages``) while the messages around it keep their identity,
 * so only the bubble that actually changed re-renders. A message mutated
 * in place would therefore *not* repaint — new content has to arrive as a
 * new object.
 */
export const ASMessageBubble = memo(ASMessageBubbleComponent);

/** First non-empty line of a thinking text, stripped of markdown marks, ~40 chars. */
function thinkingPreview(text: string): string {
	const line =
		text
			.trim()
			.split(/\r?\n/)
			.find((l) => l.trim()) ?? '';
	const clean = line.replace(/[#>*`_~]/g, '').trim();
	return clean.length > 40 ? clean.slice(0, 40) + '…' : clean;
}

function thinkingDuration(block: ThinkingBlock, now: number): number {
	const startMs = new Date(block.created_at).getTime();
	const endMs = block.finished_at ? new Date(block.finished_at).getTime() : now;
	return Math.max(0, (endMs - startMs) / 1000);
}

const thinkingTriggerClass =
	'group flex min-h-8 w-full cursor-pointer items-center gap-2 px-0 text-left text-sm text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring';

/**
 * A thinking block with a live-ticking duration header. Kept as its own
 * component so only thinking blocks pay for the per-second timer.
 */
function ThinkingBlockView({ block }: { block: ThinkingBlock }) {
	const isRunning = !block.finished_at;

	// Tick once per second while running so the elapsed time updates live.
	const [now, setNow] = useState(() => Date.now());
	useEffect(() => {
		if (!isRunning) return;
		const id = setInterval(() => setNow(Date.now()), 1000);
		return () => clearInterval(id);
	}, [isRunning]);

	const elapsedText = formatTime(thinkingDuration(block, now));
	const preview = thinkingPreview(block.thinking);
	return (
		<Collapsible>
			<CollapsibleTrigger asChild>
				<button
					type="button"
					data-slot="collapsible-trigger"
					className={thinkingTriggerClass}
				>
					{isRunning && (
						<Loader2
							className="size-3.5 shrink-0 motion-safe:animate-spin"
							aria-hidden="true"
						/>
					)}
					<TimelineStage stage="thinking" />
					<span className="shrink-0 tabular-nums">{elapsedText}</span>
					{preview && (
						<span className="min-w-0 flex-1 truncate text-xs text-muted-foreground/80">
							{preview}
						</span>
					)}
					<ChevronRight className="size-3.5 shrink-0 transition-transform group-data-[state=open]:rotate-90" />
				</button>
			</CollapsibleTrigger>
			<CollapsibleContent asChild>
				<Markdown
					animated
					isAnimating={isRunning}
					className="px-5 py-2 text-[15px] leading-relaxed text-muted-foreground"
				>
					{block.thinking}
				</Markdown>
			</CollapsibleContent>
		</Collapsible>
	);
}

/** One disclosure for a run of consecutive thinking segments. */
function ThinkingGroupView({ blocks }: { blocks: ThinkingBlock[] }) {
	const { t } = useTranslation();
	const total = blocks.reduce((sum, block) => sum + thinkingDuration(block, 0), 0);
	const preview = thinkingPreview(blocks[0].thinking);
	return (
		<Collapsible>
			<CollapsibleTrigger asChild>
				<button
					type="button"
					data-slot="collapsible-trigger"
					className={thinkingTriggerClass}
				>
					<TimelineStage stage="thinking" />
					<span className="shrink-0 tabular-nums">
						{t('messageBubble.thinkingGroupMeta', {
							count: blocks.length,
							duration: formatTime(total),
						})}
					</span>
					{preview && (
						<span className="min-w-0 flex-1 truncate text-xs text-muted-foreground/80">
							{preview}
						</span>
					)}
					<ChevronRight className="size-3.5 shrink-0 transition-transform group-data-[state=open]:rotate-90" />
				</button>
			</CollapsibleTrigger>
			<CollapsibleContent className="flex w-full flex-col gap-y-1 px-5 pb-2 pt-1">
				{blocks.map((block, index) => (
					<ThinkingSegmentView key={block.id} block={block} index={index + 1} />
				))}
			</CollapsibleContent>
		</Collapsible>
	);
}

function ThinkingSegmentView({ block, index }: { block: ThinkingBlock; index: number }) {
	const { t } = useTranslation();
	const preview = thinkingPreview(block.thinking);
	return (
		<Collapsible>
			<CollapsibleTrigger asChild>
				<button
					type="button"
					data-slot="collapsible-trigger"
					className="group flex min-h-8 w-full cursor-pointer items-center gap-2 px-0 text-left text-xs text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
				>
					<span className="shrink-0">
						{t('messageBubble.thinkingSegment', { index })}
					</span>
					<span className="shrink-0 tabular-nums">
						{formatTime(thinkingDuration(block, 0))}
					</span>
					{preview && (
						<span className="min-w-0 flex-1 truncate text-muted-foreground/80">
							{preview}
						</span>
					)}
					<ChevronRight className="size-3 shrink-0 transition-transform group-data-[state=open]:rotate-90" />
				</button>
			</CollapsibleTrigger>
			<CollapsibleContent asChild>
				<Markdown className="px-5 py-2 text-[15px] leading-relaxed text-muted-foreground">
					{block.thinking}
				</Markdown>
			</CollapsibleContent>
		</Collapsible>
	);
}

interface ASBlockProps {
	block: ExtendedContentBlock;
}

export function ASBlock({ block, ...props }: ASBlockProps) {
	const { t } = useTranslation();

	switch (block.type) {
		case 'text':
			return (
				<Markdown animated isAnimating={!block.finished_at} {...props}>
					{block.text}
				</Markdown>
			);
		case 'data': {
			const dataType = block.source.media_type.split('/')[0];
			if (dataType === 'audio') return null;
			const data =
				block.source.type === 'url'
					? block.source.url
					: `data:${block.source.media_type};base64,${block.source.data}`;
			switch (dataType) {
				case 'image':
					return (
						<Attachment>
							<AttachmentMedia variant={'image'}>
								<img src={data} alt={block.name || 'Uploaded image'} />
							</AttachmentMedia>
							<AttachmentContent>
								<AttachmentTitle>{block.name}</AttachmentTitle>
								<AttachmentDescription>
									{(
										mime.extension(block.source.media_type) || 'bin'
									).toUpperCase()}
								</AttachmentDescription>
							</AttachmentContent>
						</Attachment>
					);
				case 'video':
					return (
						<Attachment>
							<AttachmentMedia variant={'icon'}>
								<FileVideo2 />
							</AttachmentMedia>
							<AttachmentContent>
								<AttachmentTitle>{block.name}</AttachmentTitle>
								<AttachmentDescription>
									{(
										mime.extension(block.source.media_type) || 'bin'
									).toUpperCase()}
								</AttachmentDescription>
							</AttachmentContent>
						</Attachment>
					);
				default:
					// Unknown files
					return (
						<Attachment>
							<AttachmentMedia variant={'icon'}>
								<FileText />
							</AttachmentMedia>
							<AttachmentContent>
								<AttachmentTitle>{block.name}</AttachmentTitle>
								<AttachmentDescription>
									{(
										mime.extension(block.source.media_type) || 'bin'
									).toUpperCase()}
								</AttachmentDescription>
							</AttachmentContent>
						</Attachment>
					);
			}
		}
		case 'thinking':
			return <ThinkingBlockView block={block} />;
		case 'thinking_group':
			return <ThinkingGroupView blocks={block.blocks} />;
		case 'hint': {
			// Parse source: try JSON, fall back to plain string, default to t('common.message').
			let hintLabel: string;
			let hintSublabel: string | null = null;

			if (block.source) {
				try {
					const parsed = JSON.parse(block.source) as {
						label?: string;
						sublabel?: string;
					};
					// Both halves go through the same i18n table, falling
					// back to the raw text for sources it doesn't cover.
					hintLabel = parsed.label
						? t(`messageBubble.hintSource.${parsed.label.toLowerCase()}`, {
								defaultValue: parsed.label,
							})
						: block.source;
					hintSublabel = parsed.sublabel
						? t(
								`messageBubble.hintSource.${parsed.sublabel.toLowerCase().replace(/\s+/g, '_')}`,
								{ defaultValue: parsed.sublabel },
							)
						: null;
				} catch {
					hintLabel = block.source;
				}
			} else {
				hintLabel = t('common.message');
			}
			const items = getHintItems(block);
			return (
				<Collapsible>
					<CollapsibleTrigger asChild>
						<button
							type="button"
							data-slot="collapsible-trigger"
							className={cn(
								'group w-full flex min-h-8 gap-2 items-center text-left text-sm text-muted-foreground cursor-pointer outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring',
								!block.finished_at && 'text-foreground',
							)}
						>
							<span>{hintLabel + (hintSublabel ? ` - ${hintSublabel}` : '')}</span>
							<ChevronRight className="size-3 shrink-0 transition-transform group-data-[state=open]:rotate-90" />
						</button>
					</CollapsibleTrigger>
					<CollapsibleContent className="bg-muted p-2 rounded text-sm">
						{items.map((item, index) => (
							<ASBlock block={item} key={index} />
						))}
					</CollapsibleContent>
				</Collapsible>
			);
		}
		case 'tool_call_group': {
			const { title, insertions, deletions } = summarizeToolGroup(block.calls, t);
			const stage: TimelineStageKind = block.calls.some(({ call }) =>
				['Edit', 'Write'].includes(call.name),
			)
				? 'edit'
				: block.calls.some(({ call }) => call.name === 'Read')
					? 'read'
					: block.calls.some(({ call }) => ['Grep', 'Glob'].includes(call.name))
						? 'grep'
						: block.calls.every(({ result }) => result?.state === 'success')
							? 'done'
							: 'tool';
			return (
				<Collapsible defaultOpen={false} className="py-1" data-tool-group>
					<CollapsibleTrigger asChild>
						<button
							type="button"
							data-slot="collapsible-trigger"
							className="group flex min-h-8 w-full cursor-pointer items-center gap-2 px-0 text-left text-sm text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
						>
							<TimelineStage stage={stage} />
							<span className="min-w-0 flex-1 truncate">{title}</span>
							<DiffStats insertions={insertions} deletions={deletions} />
							<ChevronRight className="size-3.5 shrink-0 transition-transform group-data-[state=open]:rotate-90" />
						</button>
					</CollapsibleTrigger>
					<CollapsibleContent className="flex w-full flex-col gap-y-2 px-5 pb-3 pt-1 text-sm text-muted-foreground">
						{block.calls.map((pair) => renderToolCall(pair, t))}
					</CollapsibleContent>
				</Collapsible>
			);
		}

		default:
			return null;
	}
}
