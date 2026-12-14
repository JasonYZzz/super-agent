import { Download, Eye, FileText, X, Maximize2, Minimize2 } from 'lucide-react';
import { Dialog } from 'radix-ui';
import { lazy, Suspense, useEffect, useId, useRef, useState, type ReactElement } from 'react';

import { Markdown } from '@/components/markdown';
import { Button } from '@/components/ui/button';
import { useDocumentDrawer } from '@/hooks/useDocumentDrawer';
import { useTranslation } from '@/i18n/useI18n';
import {
	canPreview,
	isOffice,
	PreviewTooLarge,
	readPreview,
	type Preview,
	type PreviewSource,
} from '@/lib/document-preview';

const OfficeViewer = lazy(() => import('./OfficeViewer'));

export function PreviewBody({
	name,
	load,
	original,
}: {
	name: string;
	load: PreviewSource;
	original?: (file: Blob | null) => void;
}) {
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
				if (result.kind === 'office' && !controller.signal.aborted)
					original?.(result.value);
				if (result.kind === 'pdf' || result.kind === 'image') objectUrl = result.value;
				if (controller.signal.aborted) {
					if (objectUrl) URL.revokeObjectURL(objectUrl);
				} else setPreview(result);
			} catch (e) {
				if (!controller.signal.aborted)
					setError(
						e instanceof PreviewTooLarge && isOffice(name)
							? 'documents.size'
							: e instanceof PreviewTooLarge
								? 'knowledge.documentDetail.previewTooLargeTitle'
								: 'documents.loadFailed',
					);
			}
		}
		void open();
		return () => {
			controller.abort();
			original?.(null);
			if (objectUrl) URL.revokeObjectURL(objectUrl);
		};
	}, [name, original]);
	if (error) return <p role="alert">{t(error)}</p>;
	if (!preview) return <p role="status">{t('common.loading')}</p>;
	if (preview.kind === 'office')
		return (
			<Suspense fallback={<p role="status">{t('common.loading')}</p>}>
				<OfficeViewer file={preview.value} format={preview.format} />
			</Suspense>
		);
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
	outputRef,
	versions,
	name: initialName,
	title,
	load: initialLoad,
	children,
}: {
	name: string;
	title?: string;
	outputRef?: string;
	versions?: {
		ref?: string;
		name: string;
		version: number;
		parent?: number;
		load: PreviewSource;
	}[];
	load: PreviewSource;
	children?: ReactElement;
}) {
	const { t } = useTranslation();
	const drawer = useDocumentDrawer();
	const [chosen, setChosen] = useState<string>();
	const selected = versions?.find((v) => v.ref && v.ref === (chosen ?? outputRef));
	const name = selected?.name ?? initialName;
	const load = selected?.load ?? initialLoad;
	const visibleRef = selected?.ref ?? outputRef;
	const id = useId();
	const trigger = useRef<HTMLButtonElement>(null);
	const [localOpen, setLocalOpen] = useState(false);
	const [nested, setNested] = useState(false);
	const [expanded, setExpanded] = useState(false);
	const open = drawer ? drawer.active === id : localOpen;
	const dockable = Boolean(drawer?.wide && !nested);
	const split = dockable && !expanded;
	const setOutput = drawer?.setVisibleOutput;
	useEffect(() => {
		if (!setOutput || !open || !split || !visibleRef) return;
		setOutput(visibleRef);
		return () => {
			setOutput((current) => (current === visibleRef ? null : current));
		};
	}, [setOutput, open, split, visibleRef]);
	const [original, setOriginal] = useState<Blob | null>(null);
	const [downloading, setDownloading] = useState(false);
	const [failed, setFailed] = useState(false);
	async function download() {
		setDownloading(true);
		setFailed(false);
		try {
			const data = original ?? (await load(new AbortController().signal));
			const url = URL.createObjectURL(data instanceof Blob ? data : await data.blob());
			const link = document.createElement('a');
			link.href = url;
			link.download = filename;
			link.click();
			setTimeout(() => URL.revokeObjectURL(url), 30000);
		} catch {
			setFailed(true);
		} finally {
			setDownloading(false);
		}
	}
	const filename = name.split('/').at(-1) || name;
	if (!canPreview(name)) return children ?? null;
	return (
		<Dialog.Root
			open={open}
			modal={!dockable}
			onOpenChange={(next) => {
				if (next) {
					setChosen(undefined);
					setNested(Boolean(trigger.current?.closest('[role="dialog"]')));
					setExpanded(false);
					setFailed(false);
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
							<span className="max-w-[35%] truncate text-xs text-muted-foreground">
								{filename}
							</span>
						)}
						{selected && versions && versions.length > 1 && (
							<select
								className="max-w-[35%] rounded border bg-card px-2 py-1 text-sm"
								aria-label={t('textInput.versions')}
								value={visibleRef}
								onChange={(e) => {
									setChosen(e.target.value);
									setOriginal(null);
									setFailed(false);
								}}
							>
								{versions.map((v) => (
									<option key={v.ref} value={v.ref}>
										V{v.version}
										{v.parent ? ' ← V' + v.parent : ''}
									</option>
								))}
							</select>
						)}
						{(isOffice(name) || selected) && (
							<Button
								type="button"
								disabled={downloading}
								variant="ghost"
								size="icon-sm"
								aria-label={t('documents.download')}
								title={t('documents.download')}
								onClick={() => void download()}
							>
								<Download />
							</Button>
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
					{failed && (
						<p role="alert" className="px-4 py-2 text-sm text-destructive">
							{t('documents.loadFailed')}
						</p>
					)}
					<div className="document-reader min-h-0 flex-1 overflow-auto overscroll-contain px-5 py-7 sm:px-8 sm:py-10">
						<PreviewBody
							key={visibleRef ?? name}
							name={name}
							load={load}
							original={setOriginal}
						/>
					</div>
				</Dialog.Content>
			</Dialog.Portal>
		</Dialog.Root>
	);
}
