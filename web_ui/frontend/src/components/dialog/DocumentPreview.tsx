import { Eye, FileText, X, Maximize2, Minimize2 } from 'lucide-react';
import { Dialog } from 'radix-ui';
import { useEffect, useId, useRef, useState, type ReactElement } from 'react';

import { Markdown } from '@/components/markdown';
import { Button } from '@/components/ui/button';
import { useDocumentDrawer } from '@/hooks/useDocumentDrawer';
import { useTranslation } from '@/i18n/useI18n';
import {
	canPreview,
	PreviewTooLarge,
	readPreview,
	type Preview,
	type PreviewSource,
} from '@/lib/document-preview';

function PreviewBody({ name, load }: { name: string; load: PreviewSource }) {
	const { t } = useTranslation();
	const [preview, setPreview] = useState<Preview>();
	const [error, setError] = useState('');
	const source = useRef(load);
	useEffect(() => {
		const controller = new AbortController();
		let objectUrl: string | undefined;
		async function open() {
			try {
				const file = await source.current(controller.signal);
				const result = await readPreview(name, file);
				if (result.kind === 'pdf' || result.kind === 'image') objectUrl = result.value;
				if (controller.signal.aborted) {
					if (objectUrl) URL.revokeObjectURL(objectUrl);
				} else setPreview(result);
			} catch (e) {
				if (!controller.signal.aborted)
					setError(
						e instanceof PreviewTooLarge
							? 'knowledge.documentDetail.previewTooLargeTitle'
							: 'documents.loadFailed',
					);
			}
		}
		void open();
		return () => {
			controller.abort();
			if (objectUrl) URL.revokeObjectURL(objectUrl);
		};
	}, [name]);
	if (error) return <p role="alert">{t(error)}</p>;
	if (!preview) return <p role="status">{t('common.loading')}</p>;
	if (preview.kind === 'image')
		return <img className="mx-auto max-h-full object-contain" src={preview.value} alt={name} />;
	if (preview.kind === 'pdf')
		return (
			<iframe className="h-full min-h-0 w-full border-0" src={preview.value} title={name} />
		);
	if (preview.kind === 'html')
		return (
			<iframe
				sandbox=""
				referrerPolicy="no-referrer"
				className="h-full min-h-0 w-full border-0"
				srcDoc={preview.value}
				title={name}
			/>
		);
	if (!preview.value.trim()) return <p>{t('documents.empty')}</p>;
	if (preview.kind === 'markdown') return <Markdown mode="static">{preview.value}</Markdown>;
	return (
		<pre className="whitespace-pre-wrap wrap-anywhere text-sm leading-7">{preview.value}</pre>
	);
}

export function DocumentPreview({
	name,
	title,
	load,
	children,
}: {
	name: string;
	title?: string;
	load: PreviewSource;
	children?: ReactElement;
}) {
	const { t } = useTranslation();
	const drawer = useDocumentDrawer();
	const id = useId();
	const trigger = useRef<HTMLButtonElement>(null);
	const [localOpen, setLocalOpen] = useState(false);
	const [nested, setNested] = useState(false);
	const [expanded, setExpanded] = useState(false);
	const open = drawer ? drawer.active === id : localOpen;
	const split = Boolean(drawer?.wide && !nested && !expanded);
	const filename = name.split('/').at(-1) || name;
	if (!canPreview(name)) return children ?? null;
	return (
		<Dialog.Root
			open={open}
			modal={!split}
			onOpenChange={(next) => {
				if (next) {
					setNested(Boolean(trigger.current?.closest('[role="dialog"]')));
					setExpanded(false);
				}
				if (drawer) drawer.select(next ? id : null);
				else setLocalOpen(next);
			}}
		>
			<Dialog.Trigger ref={trigger} asChild>
				{children ?? (
					<Button
						type="button"
						variant="ghost"
						size="sm"
						aria-label={t('documents.previewName', { name })}
					>
						<Eye />
						{t('knowledge.documentDetail.previewTab')}
					</Button>
				)}
			</Dialog.Trigger>
			<Dialog.Portal>
				{!split && <Dialog.Overlay className="fixed inset-0 z-50 bg-black/20" />}
				<Dialog.Content
					data-document-drawer={split ? 'split' : expanded ? 'expanded' : 'overlay'}
					aria-describedby={undefined}
					onInteractOutside={(event) => {
						if (split) event.preventDefault();
					}}
					onCloseAutoFocus={(event) => {
						// Switching files opens another drawer before this one unmounts.
						if (document.querySelector('[data-document-drawer][data-state="open"]'))
							event.preventDefault();
					}}
					className="document-drawer fixed inset-y-0 right-0 z-50 flex min-w-0 flex-col overflow-hidden border-l bg-canvas text-foreground outline-none motion-safe:data-open:animate-in motion-safe:data-open:slide-in-from-right-6 motion-safe:duration-200"
				>
					<header className="flex h-14 shrink-0 items-center gap-2 border-b bg-card px-3 sm:px-4">
						<FileText
							className="size-4 shrink-0 text-muted-foreground"
							aria-hidden="true"
						/>
						<Dialog.Title
							title={title || filename}
							className="min-w-0 flex-1 truncate text-sm font-medium"
						>
							{title || filename}
						</Dialog.Title>
						{title && (
							<span className="shrink-0 text-xs text-muted-foreground">
								{filename}
							</span>
						)}
						{drawer?.wide && (
							<Button
								type="button"
								variant="ghost"
								size="icon-sm"
								aria-label={t(expanded ? 'documents.restore' : 'documents.expand')}
								title={t(expanded ? 'documents.restore' : 'documents.expand')}
								onClick={() => setExpanded(!expanded)}
							>
								{expanded ? <Minimize2 /> : <Maximize2 />}
							</Button>
						)}
						<Dialog.Close asChild>
							<Button
								type="button"
								variant="ghost"
								size="icon-sm"
								aria-label={t('common.close')}
								title={t('common.close')}
							>
								<X />
							</Button>
						</Dialog.Close>
					</header>
					<div className="document-reader min-h-0 flex-1 overflow-auto overscroll-contain px-5 py-7 sm:px-8 sm:py-10">
						<PreviewBody name={name} load={load} />
					</div>
				</Dialog.Content>
			</Dialog.Portal>
		</Dialog.Root>
	);
}
