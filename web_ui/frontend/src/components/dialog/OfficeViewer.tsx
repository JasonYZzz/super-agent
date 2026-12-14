import { ChevronLeft, ChevronRight, Minus, PanelLeft, Plus, LoaderCircle } from 'lucide-react';
import {
	getDocument,
	GlobalWorkerOptions,
	TextLayer,
	type PDFDocumentProxy,
	type RenderTask,
} from 'pdfjs-dist';
import worker from 'pdfjs-dist/build/pdf.worker.min.mjs?url';
import { useEffect, useRef, useState } from 'react';

import { ApiError, client, getBaseUrl } from '@/api/client';
import { Button } from '@/components/ui/button';
import { useTranslation } from '@/i18n/useI18n';
import { wordText } from '@/lib/document-preview';
import './office-viewer.css';

GlobalWorkerOptions.workerSrc = worker;
type Zoom = 'fit' | 'width' | number;
const levels = [10, 20, 25, 33, 50, 75, 90, 100, 110, 125, 150, 175, 200, 250, 300, 400];
const errors: Record<number, string> = {
	408: 'documents.timeout',
	413: 'documents.size',
	422: 'documents.invalid',
	429: 'documents.busy',
	503: 'documents.engine',
	504: 'documents.timeout',
};

function PdfPage({
	pdf,
	number,
	thumb = false,
	zoom = 'fit',
}: {
	pdf: PDFDocumentProxy;
	number: number;
	thumb?: boolean;
	zoom?: Zoom;
}) {
	const { t } = useTranslation();
	const box = useRef<HTMLDivElement>(null);
	const [failed, setFailed] = useState(false);
	useEffect(() => {
		const host = box.current!;
		let active = true;
		let task: RenderTask | undefined;
		let text: TextLayer | undefined;
		let visible = !thumb;
		let revision = 0;
		const clear = () => {
			revision++;
			task?.cancel();
			text?.cancel();
			host.replaceChildren();
		};
		async function paint() {
			const id = ++revision;
			try {
				const page = await pdf.getPage(number);
				if (!active || id !== revision) return;
				const view = page.getViewport({ scale: 1 });
				const width = host.clientWidth;
				const height = host.clientHeight;
				if (!width || !height) return;
				const fitWidth = width / view.width;
				const scale =
					zoom === 'fit'
						? Math.min(fitWidth, height / view.height)
						: zoom === 'width'
							? fitWidth
							: zoom / 75;
				const viewport = page.getViewport({ scale });
				const density = Math.min(
					window.devicePixelRatio || 1,
					thumb ? 1.5 : 2,
					Math.sqrt(12_000_000 / (viewport.width * viewport.height)),
					8192 / Math.max(viewport.width, viewport.height),
				);
				const sheet = document.createElement('div');
				sheet.className = 'office-paper';
				sheet.dataset.zoom = String(scale * 75);
				sheet.style.width = viewport.width + 'px';
				sheet.style.height = viewport.height + 'px';
				const canvas = document.createElement('canvas');
				canvas.width = Math.ceil(viewport.width * density);
				canvas.height = Math.ceil(viewport.height * density);
				sheet.append(canvas);
				task?.cancel();
				text?.cancel();
				task = page.render({ canvas, viewport, transform: [density, 0, 0, density, 0, 0] });
				await task.promise;
				if (!active || id !== revision) return;
				host.replaceChildren(sheet);
				setFailed(false);
				if (thumb) return;
				const layer = document.createElement('div');
				layer.className = 'office-text';
				layer.style.setProperty('--total-scale-factor', String(scale));
				sheet.append(layer);
				text = new TextLayer({
					textContentSource: page.streamTextContent(),
					container: layer,
					viewport,
				});
				await text.render().catch(() => layer.remove());
			} catch {
				if (active && id === revision) setFailed(true);
			}
		}
		const resize = new ResizeObserver(() => {
			if (visible) void paint();
		});
		resize.observe(host);
		const observer = thumb
			? new IntersectionObserver(
					([entry]) => {
						if (entry.isIntersecting === visible) return;
						visible = entry.isIntersecting;
						if (visible) void paint();
						else clear();
					},
					{ root: host.closest('nav'), rootMargin: '180px' },
				)
			: null;
		observer?.observe(host);
		return () => {
			active = false;
			resize.disconnect();
			observer?.disconnect();
			clear();
		};
	}, [pdf, number, thumb, zoom]);
	return (
		<>
			<div ref={box} className={thumb ? 'office-mini' : 'office-page'} />
			{failed && !thumb && <p role="alert">{t('documents.unavailable')}</p>}
		</>
	);
}

function Reader({ pdf, slides }: { pdf: PDFDocumentProxy; slides: boolean }) {
	const { t } = useTranslation();
	const [page, setPage] = useState(1);
	const [zoom, setZoom] = useState<Zoom>(slides ? 'fit' : 'width');
	const [hide, setHide] = useState(false);
	const rail = useRef<HTMLElement>(null);
	const stage = useRef<HTMLDivElement>(null);
	const total = pdf.numPages;
	const go = (n: number) => {
		if (Number.isInteger(n) && n >= 1 && n <= total) setPage(n);
	};
	useEffect(() => {
		const drawer = stage.current?.closest('[data-document-drawer]');
		if (drawer?.contains(document.activeElement)) stage.current?.focus({ preventScroll: true });
	}, []);
	useEffect(() => {
		stage.current?.scrollTo(0, 0);
		rail.current
			?.querySelector('[aria-current]')
			?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
	}, [page, hide]);
	function step(up: boolean) {
		const paper = stage.current?.querySelector<HTMLElement>('.office-paper');
		const current =
			typeof zoom === 'number' ? zoom : Math.round(Number(paper?.dataset.zoom)) || 100;
		setZoom(
			up
				? (levels.find((x) => x > current) ?? zoom)
				: (levels.findLast((x) => x < current) ?? zoom),
		);
	}
	const previous = t('documents.previous'),
		next = t('documents.next');
	return (
		<div
			className="office-viewer"
			tabIndex={0}
			onKeyDown={(event) => {
				if (
					event.target instanceof HTMLInputElement ||
					event.target instanceof HTMLSelectElement ||
					event.metaKey ||
					event.ctrlKey ||
					event.altKey
				)
					return;
				const key = event.key;
				if (key === 'ArrowRight' || key === 'PageDown') go(page + 1);
				else if (key === 'ArrowLeft' || key === 'PageUp') go(page - 1);
				else if (key === 'Home') go(1);
				else if (key === 'End') go(total);
				else return;
				event.preventDefault();
			}}
		>
			<div className="office-tools">
				<Button
					className="office-toggle"
					variant="ghost"
					size="icon-sm"
					aria-label={t('documents.thumbnails')}
					title={t('documents.thumbnails')}
					aria-pressed={!hide}
					onClick={() => setHide(!hide)}
				>
					<PanelLeft />
				</Button>
				<Button
					variant="ghost"
					size="icon-sm"
					aria-label={previous}
					title={previous}
					disabled={page === 1}
					onClick={() => go(page - 1)}
				>
					<ChevronLeft />
				</Button>
				<div className="office-number">
					<input
						key={page}
						aria-label={t('documents.number')}
						inputMode="numeric"
						defaultValue={page}
						onFocus={(e) => e.currentTarget.select()}
						onKeyDown={(e) => {
							if (e.key === 'Enter') e.currentTarget.blur();
						}}
						onBlur={(e) => {
							go(Number(e.target.value));
							e.target.value = String(page);
						}}
					/>
					<span aria-live="polite">/ {total}</span>
				</div>
				<Button
					variant="ghost"
					size="icon-sm"
					aria-label={next}
					title={next}
					disabled={page === total}
					onClick={() => go(page + 1)}
				>
					<ChevronRight />
				</Button>
				<div className="flex-1" />
				<Button
					variant="ghost"
					size="icon-sm"
					aria-label={t('documents.minus')}
					title={t('documents.minus')}
					disabled={zoom === levels[0]}
					onClick={() => step(false)}
				>
					<Minus />
				</Button>
				<select
					aria-label={t('documents.zoom')}
					value={zoom}
					onChange={(e) => {
						const v = e.currentTarget.value;
						setZoom(v === 'fit' || v === 'width' ? v : Number(v));
					}}
				>
					<option value="fit">{t('documents.fit')}</option>
					<option value="width">{t('documents.width')}</option>
					{levels.map((x) => (
						<option key={x} value={x}>
							{x}%
						</option>
					))}
				</select>
				<Button
					variant="ghost"
					size="icon-sm"
					aria-label={t('documents.plus')}
					title={t('documents.plus')}
					disabled={zoom === levels.at(-1)}
					onClick={() => step(true)}
				>
					<Plus />
				</Button>
			</div>
			<div className="office-content flex min-h-0 flex-1">
				{!hide && (
					<nav ref={rail} className="office-pages" aria-label={t('documents.thumbnails')}>
						{Array.from({ length: total }, (_, i) => (
							<button
								key={i}
								type="button"
								className={slides ? 'landscape' : 'portrait'}
								onClick={() => go(i + 1)}
								aria-label={t('documents.page', { page: i + 1 })}
								aria-current={page === i + 1 ? 'page' : undefined}
							>
								<PdfPage pdf={pdf} number={i + 1} thumb />
								<span>{i + 1}</span>
							</button>
						))}
					</nav>
				)}
				<div
					className="office-stage"
					ref={stage}
					tabIndex={0}
					aria-label={t('documents.page', { page })}
				>
					<PdfPage key={page} pdf={pdf} number={page} zoom={zoom} />
				</div>
			</div>
		</div>
	);
}

export default function OfficeViewer({ file, format }: { file: Blob; format: string }) {
	const { t } = useTranslation();
	const server = new URL(getBaseUrl() || location.origin);
	const local = ['localhost', '127.0.0.1', '[::1]'].includes(server.hostname);
	const [consent, setConsent] = useState(local || !(file instanceof File));
	const [retry, setRetry] = useState(0);
	const [pdf, setPdf] = useState<PDFDocumentProxy>();
	const [error, setError] = useState('');
	const [fallback, setFallback] = useState<string>();
	useEffect(() => {
		if (!consent) return;
		const controller = new AbortController();
		const signal = controller.signal;
		let task: ReturnType<typeof getDocument> | undefined;
		async function load() {
			try {
				const response = await client.stream('/documents/preview/' + format, {
					method: 'POST',
					body: file.slice(0, file.size, 'application/octet-stream'),
					silent: true,
					signal,
					timeoutMs: 90000,
				});
				const data = await response.arrayBuffer();
				if (signal.aborted) return;
				task = getDocument({ data, useWasm: false, maxImageSize: 32_000_000 });
				const doc = await task.promise;
				if (!signal.aborted) setPdf(doc);
			} catch (e) {
				if (signal.aborted) return;
				setError((e instanceof ApiError && errors[e.status]) || 'documents.unavailable');
				if (format === 'docx') {
					const value = await wordText(file).catch(() => undefined);
					if (!signal.aborted) setFallback(value);
				}
			}
		}
		// Avoid starting an upload during React's development-only effect probe.
		const start = window.setTimeout(load, 0);
		return () => {
			window.clearTimeout(start);
			controller.abort();
			void task?.destroy();
		};
	}, [file, format, retry, consent]);
	if (pdf) return <Reader pdf={pdf} slides={format.startsWith('ppt')} />;
	if (!consent)
		return (
			<div className="grid justify-items-center gap-4 text-sm">
				<p>{t('documents.remote', { server: server.origin })}</p>
				<Button onClick={() => setConsent(true)}>{t('documents.generate')}</Button>
			</div>
		);
	if (error)
		return (
			<div className="mx-auto max-w-prose space-y-4">
				<p role="alert">{t(error)}</p>
				<Button
					variant="outline"
					onClick={() => {
						setError('');
						setRetry((x) => x + 1);
					}}
				>
					{t('documents.retry')}
				</Button>
				{fallback && (
					<>
						<p className="text-sm text-muted-foreground">{t('documents.text')}</p>
						<pre className="whitespace-pre-wrap wrap-anywhere">{fallback}</pre>
					</>
				)}
			</div>
		);
	return (
		<p
			role="status"
			className="flex h-full items-center justify-center gap-2 text-sm text-muted-foreground"
		>
			<LoaderCircle className="size-4 motion-safe:animate-spin" />
			{t('documents.preparing')}
		</p>
	);
}
