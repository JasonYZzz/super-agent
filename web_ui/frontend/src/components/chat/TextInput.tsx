import type { ContentBlock, TextBlock } from '@agentscope-ai/agentscope/message';
import {
	AudioLines,
	ArrowUp,
	Blocks,
	BookText,
	FileText,
	FolderOpen,
	Mic,
	MicOff,
	Loader2,
	Paperclip,
	Plus,
	Square,
	type LucideIcon,
	Wrench,
	XIcon,
} from 'lucide-react';
import mime from 'mime';
import React, {
	useState,
	useRef,
	useEffect,
	useMemo,
	useLayoutEffect,
	type KeyboardEvent,
	useImperativeHandle,
	forwardRef,
} from 'react';
import { toast } from 'sonner';

import { ComposerPicker } from './ComposerPicker';
import { Button } from '../ui/button';
import { Kbd } from '../ui/kbd';
import { DocumentPreview } from '@/components/dialog/DocumentPreview';
import {
	Attachment,
	AttachmentAction,
	AttachmentActions,
	AttachmentContent,
	AttachmentDescription,
	AttachmentGroup,
	AttachmentMedia,
	AttachmentTitle,
} from '@/components/ui/attachment.tsx';
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuItem,
	DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Popover, PopoverAnchor, PopoverContent } from '@/components/ui/popover';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { useAudioRecorder } from '@/hooks/useAudioRecorder';
import { useComposerReferences, type ComposerResources } from '@/hooks/useComposerReferences';
import type { ReplyPhase } from '@/hooks/useMessages';
import { useRealtimeAudioRecorder } from '@/hooks/useRealtimeAudioRecorder';
import { useTranslation } from '@/i18n/useI18n.ts';
import type { RealtimeASRConfig } from '@/lib/browserRealtimeASRTransport';
import type { RealtimeConnectionState } from '@/lib/browserWebRTCTransport';
import { canPreview } from '@/lib/document-preview';
import { cn } from '@/lib/utils';

/**
 * Represents a file that has been selected and processed (or is being processed).
 */
interface ProcessedFile {
	id: string;
	file: File;
	/** Original file name for display */
	name: string;
	/** Processing status */
	status: 'processing' | 'done';
	/** The resulting ContentBlock after processing (available when status === 'done') */
	block: ContentBlock | null;
}

interface TextInputProps {
	modeControl?: React.ReactNode;
	topicAccessory?: React.ReactNode;
	modelControl?: React.ReactNode;
	permissionControl?: React.ReactNode;
	redirectCredential?: (value: string) => boolean;
	run?: import('@/api/runs').Run;
	onSend: (blocks: ContentBlock[]) => Promise<void> | void;
	placeholder?: string;
	autoComplete?: (input: string) => string | null;
	disabled?: boolean;
	className?: string;
	/**
	 * Controls which file types the file picker accepts.
	 * Uses standard MIME types and file extensions, e.g.:
	 *   - Images:    "image/*" or "image/jpeg", "image/png"
	 *   - Audio:     "audio/*" or "audio/mpeg", "audio/wav"
	 *   - Video:     "video/*"
	 *   - Plain text:"text/plain"
	 *   - PDF:       "application/pdf"
	 *   - Word:      ".doc,.docx,application/msword,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
	 *   - Excel:     ".xls,.xlsx,application/vnd.ms-excel,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
	 *
	 * When undefined → no restriction (all files allowed).
	 * When empty array [] → attachment button is disabled (model accepts no files).
	 */
	allowedInputTypes?: string[];
	/**
	 * Called immediately when a file is selected (at attach time, NOT at send time).
	 * Should resolve to a ContentBlock to include in the message, or null to skip the file.
	 * Runs concurrently for all selected files; the UI shows a loading state per file while processing.
	 */
	fileProcessor: (file: File) => Promise<ContentBlock | null>;
	/**
	 * The current reply lifecycle phase from ``useMessages``. A running
	 * reply adds a separate Stop action while Send remains available for
	 * appending another turn to the queue.
	 */
	phase?: ReplyPhase;
	/** Allow sending while a reply is parked awaiting structured input. */
	acceptsInput?: boolean;
	/** Number of accepted user turns that have not started a reply yet. */
	queuedCount?: number;
	onInterrupt?: () => void;
	/** Current browser realtime voice connection state. */
	voiceState?: RealtimeConnectionState;
	/** Starts or stops the browser realtime voice connection. */
	onVoiceToggle?: () => void;
	/** Prevents voice start when no realtime model is configured. */
	voiceDisabled?: boolean;
	/** Audio formats accepted by the selected ASR model. */
	asrInputTypes?: string[];
	/** Upload one completed recording and return its transcription. */
	onTranscribe?: (file: File) => Promise<string>;
	/** Whether the selected ASR model consumes live PCM audio. */
	asrRealtime?: boolean;
	/** Credential and model used by server-proxied realtime ASR. */
	realtimeASRConfig?: RealtimeASRConfig | null;
	/** Prevents recording when the active credential has no ASR model. */
	asrDisabled?: boolean;
	/** Restarts recorder state when its session, credential, or model changes. */
	asrResetKey?: string;
	/** Optional session tools rendered directly above the composer. */
	headerSlot?: (actions: React.ReactNode) => React.ReactNode;
	onOpenTools?: () => void;
	resources?: ComposerResources;
}

export interface TextInputRef {
	focus: () => void;
}

/** One line of 16px composer text with 1.5 leading. */
const LINE_HEIGHT_PX = 24;
/** Height of the input in its collapsed, single-line state. */
const COLLAPSED_HEIGHT_PX = 56;
/**
 * Padding rather than height: a textarea top-aligns its text, so forcing the
 * height would leave dead space under the caret instead of centring the line.
 */
const TEXTAREA_PADDING_Y_PX = (COLLAPSED_HEIGHT_PX - LINE_HEIGHT_PX) / 2;
/** Growth stops after six lines of text; the textarea scrolls beyond that. */
const MAX_HEIGHT_PX = LINE_HEIGHT_PX * 6 + TEXTAREA_PADDING_Y_PX * 2;

/**
 * A text input component with file attachment support and autocomplete functionality.
 *
 * @param root0 - The component props.
 * @param root0.onSend - Callback function to handle sending content blocks.
 * @param root0.placeholder - Placeholder text for the input field.
 * @param root0.autoComplete - Function to provide autocomplete suggestions.
 * @param root0.disabled - Whether the input is disabled.
 * @param root0.className - Additional CSS classes for styling.
 * @param root0.queuedCount - Accepted turns waiting to start.
 * @param root0.onInterrupt - Stops the currently active reply.
 * @returns A TextInput component.
 */
export const TextInput = forwardRef<TextInputRef, TextInputProps>(
	(
		{
			run,
			onSend,
			redirectCredential,
			placeholder,
			autoComplete,
			disabled = false,
			className,
			allowedInputTypes,
			fileProcessor,
			phase = 'idle',
			acceptsInput = false,
			queuedCount = 0,
			onInterrupt,
			voiceState = 'idle',
			onVoiceToggle,
			voiceDisabled = false,
			asrInputTypes = [],
			onTranscribe,
			asrRealtime = false,
			realtimeASRConfig = null,
			asrDisabled = false,
			asrResetKey = '',
			modeControl,
			topicAccessory,
			modelControl,
			permissionControl,
			headerSlot,
			onOpenTools,
			resources,
		},
		ref,
	) => {
		const { t } = useTranslation();
		const defaultPlaceholder = placeholder || t('chat.inputPlaceholder');
		const [value, setValue] = useState('');
		const [files, setFiles] = useState<ProcessedFile[]>([]);
		const [isFocused, setIsFocused] = useState(false);
		const [submitting, setSubmitting] = useState(false);
		const mountedRef = useRef(false);
		useLayoutEffect(() => {
			mountedRef.current = true;
			return () => {
				mountedRef.current = false;
			};
		}, []);
		const textareaRef = useRef<HTMLTextAreaElement>(null);
		const picker = useComposerReferences({
			resources: disabled || acceptsInput ? undefined : resources,
			value,
			setValue,
			textarea: textareaRef,
		});
		const fileInputRef = useRef<HTMLInputElement>(null);
		const asrContextRef = useRef({ key: asrResetKey, mounted: true });

		useEffect(() => {
			asrContextRef.current = { key: asrResetKey, mounted: true };
			return () => {
				asrContextRef.current.mounted = false;
			};
		}, [asrResetKey]);

		const handleRecorded = async (file: File) => {
			if (!onTranscribe) return;
			const requestKey = asrResetKey;
			const transcript = (await onTranscribe(file)).trim();
			if (!asrContextRef.current.mounted || asrContextRef.current.key !== requestKey) return;
			if (!transcript) {
				toast.info(t('textInput.transcriptionEmpty'));
				return;
			}
			setValue((current) =>
				current.trimEnd() ? `${current.trimEnd()} ${transcript}` : transcript,
			);
			requestAnimationFrame(() => textareaRef.current?.focus());
		};

		const handleRecordingError = (error: unknown) => {
			const permissionDenied =
				error instanceof DOMException &&
				(error.name === 'NotAllowedError' || error.name === 'SecurityError');
			toast.error(
				permissionDenied
					? t('textInput.microphonePermissionDenied')
					: t('textInput.transcriptionFailed'),
			);
		};

		const audioRecorder = useAudioRecorder({
			acceptedTypes: asrInputTypes,
			resetKey: asrResetKey,
			onRecorded: handleRecorded,
			onError: handleRecordingError,
		});
		const realtimeBaseRef = useRef('');
		const realtimeAudioRecorder = useRealtimeAudioRecorder({
			config: realtimeASRConfig,
			resetKey: asrResetKey,
			onStart: () => {
				realtimeBaseRef.current = value.trimEnd();
			},
			onTranscript: (text, isLast) => {
				const transcript = text.trim();
				const base = realtimeBaseRef.current;
				setValue(base && transcript ? `${base} ${transcript}` : base || transcript);
				if (isLast) {
					if (!transcript) toast.info(t('textInput.transcriptionEmpty'));
					requestAnimationFrame(() => textareaRef.current?.focus());
				}
			},
			onError: handleRecordingError,
		});
		const speechRecorder = asrRealtime ? realtimeAudioRecorder : audioRecorder;
		const speechInputBusy = speechRecorder.state !== 'idle';
		const speechHandlerUnavailable = asrRealtime ? !realtimeASRConfig : !onTranscribe;
		const speechInputDisabled =
			speechRecorder.state !== 'recording' &&
			(disabled ||
				phase !== 'idle' ||
				asrDisabled ||
				speechHandlerUnavailable ||
				!speechRecorder.supported ||
				speechRecorder.state !== 'idle');
		const speechInputTooltip = (() => {
			if (speechRecorder.state === 'requesting') {
				return t('textInput.requestingMicrophone');
			}
			if (speechRecorder.state === 'recording') {
				return t('textInput.stopRecording');
			}
			if (speechRecorder.state === 'transcribing') {
				return t('textInput.transcribing');
			}
			if (asrDisabled || speechHandlerUnavailable) {
				return t('textInput.asrUnavailable');
			}
			if (!speechRecorder.supported) {
				return t('textInput.recordingUnsupported');
			}
			return t('textInput.startRecording');
		})();

		// Derive the accept attribute for the hidden file input
		const acceptAttr =
			allowedInputTypes && allowedInputTypes.length > 0
				? allowedInputTypes.join(',')
				: undefined;

		// Attachment button is disabled when the model explicitly accepts no file types
		const attachDisabled =
			disabled || (allowedInputTypes !== undefined && allowedInputTypes.length === 0);

		// Whether any file is still being processed (block send until all done)
		const hasProcessing = files.some((f) => f.status === 'processing');

		// A finished attachment is content on its own: the composer can send it
		// without any text, and the file processor already built the DataBlock.
		const hasReadyAttachment = files.some((f) => f.status === 'done' && f.block !== null);

		// Something to send: either text or a processed attachment.
		const hasContent =
			value.trim().length > 0 ||
			hasReadyAttachment ||
			(!acceptsInput && picker.references.length > 0);

		// Keep a draft addressed to the turn that was visible when editing began.
		const [target, setTarget] = useState<string | null | undefined>();
		const hasDraft = hasContent || files.length > 0;
		const current = run?.id ?? null;
		if (!hasDraft && !submitting && target !== undefined) setTarget(undefined);
		if (hasDraft && target === undefined) setTarget(current);
		const stale = hasDraft && target !== undefined && target !== current && !acceptsInput;
		const received = run?.supplements_received ?? 0;
		const sent = run?.supplements_sent ?? 0;
		useImperativeHandle(ref, () => ({
			focus: () => textareaRef.current?.focus(),
		}));

		// Grow the textarea with its content. The ``auto`` reset is what lets it
		// shrink again — ``scrollHeight`` never reports less than the current height.
		useLayoutEffect(() => {
			const textarea = textareaRef.current;
			if (!textarea) return;
			textarea.style.height = 'auto';
			textarea.style.height = `${textarea.scrollHeight}px`;
		}, [value]);

		// Calculate autocomplete suggestion using useMemo
		const suggestion = useMemo(() => {
			if (autoComplete && value && isFocused) {
				const result = autoComplete(value);
				// Only return the part after the cursor
				if (result && result.startsWith(value)) {
					return result.substring(value.length);
				}
				return result || '';
			}
			return '';
		}, [value, autoComplete, isFocused]);

		const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
			if (e.nativeEvent.isComposing || e.keyCode === 229) return;
			if (
				picker.open &&
				['Escape', 'ArrowDown', 'ArrowUp', 'Enter', 'Tab'].includes(e.key) &&
				!(e.key === 'Enter' && e.shiftKey)
			) {
				e.preventDefault();
				if (e.key === 'Escape') picker.close();
				else if (e.key === 'ArrowDown' || e.key === 'ArrowUp')
					picker.move(e.key === 'ArrowDown' ? 1 : -1);
				else if (picker.options[picker.index])
					void picker.choose(picker.options[picker.index]);
				else if (!picker.loading) picker.close();
				return;
			}

			// Tab key to select autocomplete
			if (e.key === 'Tab' && suggestion) {
				e.preventDefault();
				setValue(value + suggestion);
				return;
			}

			// Enter to send message, Shift+Enter for new line
			if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
				e.preventDefault();
				void handleSend();
			}
		};

		const handleSend = async () => {
			if (
				stale ||
				!hasContent ||
				disabled ||
				hasProcessing ||
				submitting ||
				picker.installingSkill ||
				speechInputBusy ||
				(acceptsInput && files.length > 0)
			)
				return;

			const blocks: ContentBlock[] = [];

			const draft = value.trim();
			const text = acceptsInput ? draft : picker.messageText(draft);
			if (text) {
				const textBlock: TextBlock = {
					id: crypto.randomUUID(),
					type: 'text',
					text,
					created_at: new Date().toISOString(),
					finished_at: new Date().toISOString(),
				};
				blocks.push(textBlock);
			}

			// Add processed file blocks (skip errored ones)
			files.forEach((f) => {
				if (f.status === 'done' && f.block) {
					blocks.push(f.block);
				}
			});

			const submittedValue = value;
			const submittedFiles = files;
			const submittedReferences = acceptsInput ? [] : picker.references;
			picker.close();
			if (!acceptsInput) picker.setReferences([]);
			setSubmitting(true);
			// Start a fresh draft immediately. If the request fails, merge the
			// submitted draft back without erasing anything typed meanwhile.
			setValue('');
			setFiles([]);
			try {
				await onSend(blocks);
				if (mountedRef.current) setTarget(undefined);
			} catch {
				if (!mountedRef.current) return;
				// The API layer reports the error; restore both the failed turn
				// and any new draft content so neither is silently lost.
				setValue((current) => (current ? `${submittedValue}\n${current}` : submittedValue));
				setFiles((current) => [...submittedFiles, ...current]);
				if (submittedReferences.length)
					picker.setReferences((current) => [
						...submittedReferences,
						...current.filter(
							(ref) =>
								!submittedReferences.some(
									(previous) =>
										previous.kind === ref.kind && previous.value === ref.value,
								),
						),
					]);
			} finally {
				if (mountedRef.current) setSubmitting(false);
			}
		};

		const replyActive = phase !== 'idle' || !!run;
		const voiceActive = voiceState === 'active' || voiceState === 'connecting';

		/**
		 * The primary action controls realtime voice when it is connected,
		 * otherwise it sends a normal or queued text turn. A running text
		 * reply gets its own Stop button so sending remains available.
		 */
		const actionButton: {
			icon: LucideIcon;
			tooltip: string;
			disabled: boolean;
			variant: 'default' | 'ghost';
			onClick: (() => void) | undefined;
		} = (() => {
			if (voiceState === 'connecting') {
				return {
					icon: Loader2,
					tooltip: t('realtime.stop'),
					disabled: false,
					variant: 'default',
					onClick: onVoiceToggle,
				};
			}
			if (voiceState === 'active') {
				return {
					icon: Square,
					tooltip: t('realtime.stop'),
					disabled: false,
					variant: 'default',
					onClick: onVoiceToggle,
				};
			}
			if (hasContent || replyActive || submitting) {
				return {
					icon: submitting ? Loader2 : ArrowUp,
					tooltip: run
						? t('textInput.supplement')
						: replyActive && !acceptsInput
							? t('textInput.queue')
							: t('textInput.send'),
					disabled:
						disabled ||
						stale ||
						!hasContent ||
						hasProcessing ||
						submitting ||
						Boolean(picker.installingSkill) ||
						speechInputBusy ||
						(acceptsInput && files.length > 0),
					variant: 'default',
					onClick: handleSend,
				};
			}
			return {
				icon: AudioLines,
				tooltip: voiceDisabled ? t('realtime.selectFirst') : t('realtime.start'),
				disabled: voiceDisabled || speechInputBusy,
				variant: 'ghost',
				onClick: onVoiceToggle,
			};
		})();

		const addFiles = (selected: File[]) => {
			selected.forEach((file) => {
				// Insert a placeholder in processing state
				const placeholder: ProcessedFile = {
					id: crypto.randomUUID(),
					file,
					name: file.name,
					status: 'processing',
					block: null,
				};

				setFiles((prev) => [...prev, placeholder]);

				fileProcessor(file)
					.then((block) => {
						setFiles(
							(prev) =>
								prev
									.map((f) =>
										f === placeholder
											? block
												? { ...f, status: 'done', block }
												: null
											: f,
									)
									.filter(Boolean) as ProcessedFile[],
						);
					})
					.catch(() => {
						// Caller is responsible for error notification (e.g. toast).
						// Just silently remove the entry here.
						setFiles((prev) => prev.filter((f) => f !== placeholder));
					});
			});
		};

		return (
			<Popover
				open={picker.open}
				onOpenChange={(open) => {
					if (!open) picker.close();
				}}
			>
				<PopoverAnchor asChild>
					<div className={cn('flex flex-col', className)}>
						{headerSlot?.(null)}
						{stale ? (
							<div
								role="status"
								className="mb-1 flex items-center justify-between gap-2 text-sm text-muted-foreground"
							>
								{t('textInput.changed')}
								<Button
									type="button"
									variant="outline"
									size="sm"
									onClick={() => setTarget(current)}
								>
									{t(run ? 'textInput.retarget' : 'textInput.keep')}
								</Button>
							</div>
						) : run && ['running', 'queued'].includes(run.state) ? (
							<p role="status" className="mb-1 px-2 text-xs text-muted-foreground">
								{t(
									received > sent
										? 'textInput.received'
										: received
											? 'textInput.dispatched'
											: 'textInput.supplementHint',
								)}
							</p>
						) : null}
						<div
							id="tour-chat-input"
							className="flex w-full flex-col rounded-[20px] border border-input/80 bg-card px-2 pt-1 transition-colors sm:px-3 sm:pt-2"
							data-tour="chat-input"
							onDragOver={(event) => {
								if (event.dataTransfer.types.includes('Files'))
									event.preventDefault();
							}}
							onDrop={(event) => {
								if (!event.dataTransfer.types.includes('Files')) return;
								event.preventDefault();
								if (!attachDisabled) addFiles(Array.from(event.dataTransfer.files));
							}}
						>
							{!acceptsInput && picker.references.length > 0 && (
								<div className="flex flex-wrap gap-1 px-2 pt-2">
									{picker.references.map((ref) => (
										<span
											key={ref.kind + '-' + ref.value}
											title={ref.value}
											className="flex max-w-full items-center gap-1 rounded-full bg-muted pl-2 pr-0.5 text-xs"
										>
											{ref.kind === 'skill' ? (
												<DocumentPreview
													name="SKILL.md"
													title={ref.label}
													load={async () =>
														new Blob([
															resources?.skills.find(
																(s) => s.name === ref.value,
															)?.markdown || t('skill.noReadme'),
														])
													}
												>
													<button
														type="button"
														className="flex min-w-0 items-center gap-1 py-1 hover:underline"
													>
														<BookText className="size-3.5 shrink-0" />
														<span className="truncate">
															{ref.label}
														</span>
													</button>
												</DocumentPreview>
											) : (
												<>
													<span className="text-muted-foreground">
														{t('composer.' + ref.kind)}
													</span>
													<span className="truncate">{ref.label}</span>
												</>
											)}
											<Button
												type="button"
												variant="ghost"
												size="icon-xs"
												aria-label={t('composer.remove', {
													name: ref.label,
												})}
												onClick={() =>
													picker.setReferences((current) =>
														current.filter((item) => item !== ref),
													)
												}
											>
												<XIcon />
											</Button>
										</span>
									))}
								</div>
							)}
							{files.length > 0 && (
								<AttachmentGroup className={'w-full max-w-full px-1 mt-1'}>
									{files.map((file, index) => {
										const isImage =
											file.block &&
											file.block.type === 'data' &&
											file.block.source.media_type.startsWith('image/');
										let data: undefined | string;
										if (file.block && file.block.type === 'data') {
											const block = file.block;
											data =
												block.source.type === 'url'
													? block.source.url
													: `data:${block.source.media_type};base64,${block.source.data}`;
										}

										return (
											<Attachment key={file.id}>
												<AttachmentMedia
													variant={isImage ? 'image' : 'icon'}
												>
													{file.status === 'processing' ? (
														<Loader2 className="size-3 shrink-0 animate-spin" />
													) : isImage ? (
														<img src={data} alt={file.name} />
													) : (
														<FileText className="size-3" />
													)}
												</AttachmentMedia>
												<AttachmentContent>
													<AttachmentTitle>
														{canPreview(file.name) ? (
															<DocumentPreview
																name={file.name}
																load={async () => file.file}
															>
																<button
																	type="button"
																	className="truncate hover:underline"
																>
																	{file.name}
																</button>
															</DocumentPreview>
														) : (
															file.name
														)}
													</AttachmentTitle>
													<AttachmentDescription>
														{file.status === 'processing'
															? t('common.uploading')
															: (
																	mime.getExtension(
																		mime.getType(file.name) ||
																			'bin',
																	) || 'bin'
																).toUpperCase()}
													</AttachmentDescription>
												</AttachmentContent>
												<AttachmentActions>
													<AttachmentAction
														onClick={() =>
															setFiles(
																files.filter((_, i) => i !== index),
															)
														}
													>
														<XIcon />
													</AttachmentAction>
												</AttachmentActions>
											</Attachment>
										);
									})}
								</AttachmentGroup>
							)}

							<div className="relative flex flex-col">
								<div className="flex items-start">
									{topicAccessory}
									<div className="relative min-w-0 flex-1">
										{/* ``block`` — inline-block would sit on the text baseline and
							    leave a descender gap that makes the wrapper taller. */}
										<textarea
											id="chat-message-input"
											ref={textareaRef}
											value={value}
											onChange={(e) => {
												if (redirectCredential?.(e.target.value)) {
													setValue('');
													picker.close();
													return;
												}
												setValue(e.target.value);
												if (!(e.nativeEvent as InputEvent).isComposing)
													picker.updateTrigger(
														e.target.value,
														e.target.selectionStart,
														e.target.selectionEnd,
													);
											}}
											onSelect={(e) => {
												if (!picker.open) return;
												const input = e.currentTarget;
												picker.updateTrigger(
													input.value,
													input.selectionStart,
													input.selectionEnd,
												);
											}}
											onCompositionEnd={(e) => {
												const input = e.currentTarget;
												picker.updateTrigger(
													input.value,
													input.selectionStart,
													input.selectionEnd,
												);
											}}
											aria-autocomplete={resources ? 'list' : undefined}
											aria-controls={picker.open ? picker.listId : undefined}
											aria-activedescendant={
												picker.open && picker.options.length
													? picker.listId + '-' + picker.index
													: undefined
											}
											onKeyDown={handleKeyDown}
											onFocus={() => setIsFocused(true)}
											onBlur={() => setIsFocused(false)}
											placeholder={defaultPlaceholder}
											disabled={disabled}
											readOnly={
												Boolean(picker.installingSkill) ||
												(asrRealtime && speechInputBusy)
											}
											rows={1}
											className="block w-full resize-none rounded-md border-0 bg-transparent px-3 text-base outline-none placeholder:text-muted-foreground focus:outline-none disabled:cursor-not-allowed disabled:opacity-50"
											style={{
												minHeight: `${COLLAPSED_HEIGHT_PX}px`,
												maxHeight: `${MAX_HEIGHT_PX}px`,
												lineHeight: `${LINE_HEIGHT_PX}px`,
												paddingTop: `${TEXTAREA_PADDING_Y_PX}px`,
												paddingBottom: `${TEXTAREA_PADDING_Y_PX}px`,
												overflowY: 'auto',
											}}
											autoFocus={true}
										/>

										{/* Autocomplete overlay — its padding and line-height mirror the
							    textarea's, or the suggestion drifts off the real text. */}
										{suggestion && isFocused && !picker.open && (
											<div
												className="pointer-events-none absolute left-0 top-0 px-3 text-base"
												style={{
													lineHeight: `${LINE_HEIGHT_PX}px`,
													paddingTop: `${TEXTAREA_PADDING_Y_PX}px`,
													paddingBottom: `${TEXTAREA_PADDING_Y_PX}px`,
													whiteSpace: 'pre-wrap',
													wordWrap: 'break-word',
												}}
											>
												{/* Invisible input text */}
												<span className="invisible">{value}</span>
												{/* Suggestion text */}
												<span className="text-muted-foreground">
													{suggestion}
												</span>
												{/* Tab hint */}
												<span className="ml-2 text-xs text-muted-foreground">
													<Kbd>Tab</Kbd> {t('textInput.toComplete')}
												</span>
											</div>
										)}
									</div>
								</div>

								{/* Collapsed-height box centring the buttons, so a single line still
						    reads as centred while the row bottom-aligns them. */}
								<div className="flex flex-wrap items-center gap-1 pb-1">
									<DropdownMenu>
										<DropdownMenuTrigger asChild>
											<Button
												type="button"
												variant="ghost"
												size="icon-lg"
												aria-label={t('composer.moreActions')}
												tooltip={t('composer.moreActions')}
												className="shrink-0 rounded-md"
											>
												<Plus className="size-5" />
											</Button>
										</DropdownMenuTrigger>
										<DropdownMenuContent
											align="start"
											side="top"
											className="w-64"
										>
											<DropdownMenuItem
												disabled={attachDisabled}
												onSelect={() => fileInputRef.current?.click()}
											>
												<Paperclip />
												{t('textInput.attach')}
											</DropdownMenuItem>
											<DropdownMenuItem
												disabled={!resources || disabled || acceptsInput}
												onSelect={() => picker.show('workspace')}
											>
												<FolderOpen />
												{t('composer.workspace')}
											</DropdownMenuItem>
											<DropdownMenuItem
												disabled={!resources || disabled || acceptsInput}
												onSelect={() => picker.show('capabilities')}
											>
												<Blocks />
												{t('composer.capabilities')}
											</DropdownMenuItem>
											{onOpenTools && (
												<DropdownMenuItem onSelect={onOpenTools}>
													<Wrench />
													{t('composer.sessionTools')}
												</DropdownMenuItem>
											)}
										</DropdownMenuContent>
									</DropdownMenu>
									{modeControl}
									{permissionControl}
									<div className="ml-auto flex min-w-0 max-w-full items-center gap-0.5">
										{modelControl}
										{/* Speech-to-text recording */}
										<Tooltip>
											<TooltipTrigger asChild>
												<span
													className="inline-flex shrink-0"
													tabIndex={speechInputDisabled ? 0 : undefined}
												>
													<Button
														type="button"
														aria-label={speechInputTooltip}
														variant="ghost"
														size="icon-lg"
														onClick={speechRecorder.toggle}
														disabled={speechInputDisabled}
														className={cn(
															'relative shrink-0 rounded-full transition-colors',
															speechRecorder.state === 'recording' &&
																'bg-destructive/10 text-destructive hover:bg-destructive/15 hover:text-destructive',
														)}
													>
														{speechRecorder.state === 'requesting' ||
														speechRecorder.state === 'transcribing' ? (
															<Loader2 className="size-4 animate-spin" />
														) : speechRecorder.state === 'recording' ? (
															<MicOff className="size-4" />
														) : (
															<Mic className="size-4" />
														)}
													</Button>
												</span>
											</TooltipTrigger>
											<TooltipContent>{speechInputTooltip}</TooltipContent>
										</Tooltip>

										{/* Keep Stop and Send separate while a reply is active:
							    users can enqueue another turn without losing the
							    ability to interrupt the current generation. */}
										{replyActive && !voiceActive && (
											<Tooltip>
												<TooltipTrigger asChild>
													<Button
														type="button"
														variant="outline"
														onClick={onInterrupt}
														disabled={phase === 'interrupting'}
														size="icon-lg"
														className="shrink-0 rounded-md"
													>
														<Square className="h-4 w-4" />
													</Button>
												</TooltipTrigger>
												<TooltipContent>
													{phase === 'interrupting'
														? t('textInput.stopping')
														: t('textInput.stop')}
												</TooltipContent>
											</Tooltip>
										)}

										{/* Voice or Send — driven by ``actionButton`` config. */}
										<Tooltip>
											<TooltipTrigger asChild>
												<span
													className="inline-flex shrink-0"
													tabIndex={actionButton.disabled ? 0 : undefined}
												>
													<Button
														type="button"
														aria-label={actionButton.tooltip}
														variant={actionButton.variant}
														onClick={actionButton.onClick}
														disabled={actionButton.disabled}
														size="icon-lg"
														className={cn(
															'relative shrink-0 rounded-full transition-colors',
															voiceState === 'active' &&
																'before:absolute before:inset-[-4px] before:rounded-lg before:border before:border-primary/30 before:animate-pulse',
														)}
													>
														<actionButton.icon
															className={cn(
																'h-4 w-4',
																(voiceState === 'connecting' ||
																	submitting) &&
																	'animate-spin',
															)}
														/>
													</Button>
												</span>
											</TooltipTrigger>
											<TooltipContent>{actionButton.tooltip}</TooltipContent>
										</Tooltip>
									</div>
									{/* Hidden file input */}
									<input
										ref={fileInputRef}
										disabled={attachDisabled}
										type="file"
										multiple
										accept={acceptAttr}
										onChange={(event) => {
											addFiles(Array.from(event.target.files ?? []));
											event.target.value = '';
										}}
										className="hidden"
									/>
								</div>
							</div>
						</div>
						{queuedCount > 0 && (
							<div
								className="px-3 text-xs text-muted-foreground"
								role="status"
								aria-live="polite"
							>
								{t('textInput.queued', { count: queuedCount })}
							</div>
						)}
					</div>
				</PopoverAnchor>
				<PopoverContent
					side="top"
					align="start"
					className="w-[min(30rem,var(--radix-popover-trigger-width))] min-w-64"
					onOpenAutoFocus={(event) => event.preventDefault()}
					onCloseAutoFocus={(event) => event.preventDefault()}
					onInteractOutside={(event) => {
						if (event.target === textareaRef.current) event.preventDefault();
					}}
				>
					<ComposerPicker picker={picker} />
				</PopoverContent>
			</Popover>
		);
	},
);

TextInput.displayName = 'TextInput';
