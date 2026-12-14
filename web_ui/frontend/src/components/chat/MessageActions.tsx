import { Check, Copy, Pencil } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { toast } from 'sonner';

import { Bubble, BubbleContent } from '@/components/ui/bubble';
import { Button } from '@/components/ui/button';
import { useMessageScroller } from '@/components/ui/message-scroller';
import { useTranslation } from '@/i18n/useI18n';
import { copyToClipboard } from '@/utils/common';

export function CopyButton({ text }: { text: string }) {
	const { t } = useTranslation();
	const [copied, setCopied] = useState(false);
	const timer = useRef<number | undefined>(undefined);
	useEffect(() => () => window.clearTimeout(timer.current), []);
	const label = t(copied ? 'messageBubble.copied' : 'messageBubble.copy');
	return (
		<Button
			type="button"
			variant="ghost"
			size="icon-xs"
			className="text-muted-foreground"
			aria-label={label}
			tooltip={label}
			onClick={async () => {
				if (!(await copyToClipboard(text))) {
					toast.error(t('messageBubble.copyFailed'));
					return;
				}
				setCopied(true);
				window.clearTimeout(timer.current);
				timer.current = window.setTimeout(() => setCopied(false), 1800);
			}}
		>
			{copied ? <Check className="size-4" /> : <Copy className="size-4" />}
		</Button>
	);
}

export type EditMessage = (target: {
	message_id: string;
	run_id?: string;
	text: string;
	request_id: string;
}) => Promise<void>;

export function UserPrompt({
	text,
	messageId,
	runId,
	onEdit,
	children,
}: {
	text: string;
	messageId?: string;
	runId?: string;
	onEdit?: EditMessage;
	children?: ReactNode;
}) {
	const { t } = useTranslation();
	const [draft, setDraft] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState('');
	const key = useRef('');
	const { scrollToMessage } = useMessageScroller();
	const editing = draft !== null;
	useEffect(() => {
		if (!editing || !messageId) return;
		const frame = requestAnimationFrame(() =>
			scrollToMessage(runId ?? messageId, {
				align: 'start',
				behavior: 'instant',
				scrollMargin: 12,
			}),
		);
		return () => cancelAnimationFrame(frame);
	}, [editing, messageId, runId, scrollToMessage]);
	const trigger = useRef<HTMLButtonElement>(null);
	const cancel = () => {
		setDraft(null);
		setError('');
		requestAnimationFrame(() => trigger.current?.focus());
	};
	if (draft !== null) {
		const submit = async () => {
			if (!onEdit || !messageId || busy || !draft.trim() || draft.trim() === text.trim())
				return;
			setBusy(true);
			setError('');
			try {
				await onEdit({
					message_id: messageId,
					run_id: runId,
					text: draft.trim(),
					request_id: key.current,
				});
				cancel();
			} catch (e) {
				setError(e instanceof Error ? e.message : t('run.actionError'));
			} finally {
				setBusy(false);
			}
		};
		return (
			<div className="w-full rounded-3xl bg-muted px-4 py-3" data-message-editor>
				<textarea
					autoFocus
					aria-label={t('messageBubble.edit')}
					rows={2}
					maxLength={32000}
					className="max-h-[45vh] min-h-16 w-full resize-none bg-transparent leading-relaxed outline-none [field-sizing:content]"
					readOnly={busy}
					value={draft}
					onChange={(e) => {
						key.current = crypto.randomUUID();
						setDraft(e.target.value);
						setError('');
					}}
					onKeyDown={(e) => {
						if (e.nativeEvent.isComposing || busy) return;
						if (e.key === 'Escape') {
							e.preventDefault();
							cancel();
						}
						if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
							e.preventDefault();
							void submit();
						}
					}}
				/>
				{error && (
					<p role="alert" className="text-sm text-destructive">
						{error}
					</p>
				)}
				<div className="mt-2 flex flex-wrap items-center justify-end gap-2">
					<span className="mr-auto text-xs text-muted-foreground">
						{t('messageBubble.branchHint')}
					</span>
					<Button
						type="button"
						size="sm"
						variant="outline"
						className="rounded-full"
						disabled={busy}
						onClick={cancel}
					>
						{t('messageBubble.cancelEdit')}
					</Button>
					<Button
						type="button"
						size="sm"
						className="rounded-full"
						disabled={!onEdit || busy || !draft.trim() || draft.trim() === text.trim()}
						onClick={() => void submit()}
					>
						{t('messageBubble.resend')}
					</Button>
				</div>
			</div>
		);
	}
	return (
		<div data-role="user" className="group/prompt flex min-w-0 flex-col items-end gap-1">
			<Bubble align="end" variant="muted" className="max-w-[92%] sm:max-w-[76%]">
				<BubbleContent className="grid gap-2 px-4 py-3">
					{text && (
						<p className="whitespace-pre-wrap wrap-anywhere text-base leading-relaxed">
							{text}
						</p>
					)}
					{children}
				</BubbleContent>
			</Bubble>
			{text && (
				<div className="flex items-center pr-1 text-muted-foreground transition-opacity [@media(hover:hover)]:opacity-0 group-hover/prompt:opacity-100 group-focus-within/prompt:opacity-100">
					<CopyButton text={text} />
					{messageId && onEdit && (
						<Button
							ref={trigger}
							type="button"
							variant="ghost"
							size="icon-xs"
							tooltip={t('messageBubble.edit')}
							aria-label={t('messageBubble.edit')}
							onClick={() => {
								key.current = crypto.randomUUID();
								setDraft(text);
							}}
						>
							<Pencil className="size-4" />
						</Button>
					)}
				</div>
			)}
		</div>
	);
}
