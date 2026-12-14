import { ChevronLeft, ChevronRight, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

import { samplePages, type Entry } from './launcherSelection';
import { Button } from '@/components/ui/button';
import { useTranslation } from '@/i18n/useI18n';
import './templatePreview.css';

function PreviewImage({ path, alt, ratio }: { path: string; alt: string; ratio?: number }) {
	const [failed, setFailed] = useState(false);
	const { t } = useTranslation();
	return failed ? (
		<p className="p-5 text-sm text-muted-foreground" role="status">
			{t('pptLauncher.unavailablePage')} · {alt}
		</p>
	) : (
		<img
			src={path}
			alt={alt}
			loading="lazy"
			decoding="async"
			style={{ aspectRatio: ratio }}
			onError={() => setFailed(true)}
		/>
	);
}

export function TemplatePreview({
	entry,
	title,
	description,
	paired,
	action,
	selected,
	onUse,
	onClose,
}: {
	entry: Entry;
	title: string;
	description: string;
	paired?: string;
	action: string;
	selected: boolean;
	onUse: () => void;
	onClose: () => void;
}) {
	const { t } = useTranslation();
	const tr = (key: string) => t('pptLauncher.' + key);
	const images = samplePages(entry);
	const [page, setPage] = useState(0);
	const viewport = useRef<HTMLDivElement>(null);
	function go(index: number) {
		const pane = viewport.current;
		if (pane && images.length > 1) {
			pane.scrollTo({
				top: (index / (images.length - 1)) * (pane.scrollHeight - pane.clientHeight),
			});
		}
	}
	function trackPage() {
		const pane = viewport.current;
		if (!pane || images.length < 2) return;
		const range = pane.scrollHeight - pane.clientHeight;
		setPage(range ? Math.round((pane.scrollTop / range) * (images.length - 1)) : 0);
	}
	useEffect(() => {
		viewport.current?.focus({ preventScroll: true });
		viewport.current?.closest('section')?.scrollIntoView({ block: 'nearest' });
	}, []);
	return (
		<section
			className="ppt-template-preview"
			data-single={images.length === 1}
			aria-label={title}
			onKeyDown={(e) => {
				if (e.key === 'Escape') {
					e.stopPropagation();
					onClose();
				}
			}}
		>
			<div
				ref={viewport}
				className="ppt-template-pages"
				role="region"
				aria-label={tr('samplePages')}
				tabIndex={0}
				onScroll={trackPage}
			>
				{images.map((src, i) => (
					<figure key={src}>
						<PreviewImage
							path={src}
							alt={t('pptLauncher.sampleNumber', { name: title, n: i + 1 })}
							ratio={entry.page_ratio}
						/>
					</figure>
				))}
				{!images.length && <p className="p-6 text-muted-foreground">{tr('noCover')}</p>}
			</div>
			<div className="ppt-template-info">
				<header className="flex items-start justify-between gap-3">
					<div>
						<p className="mb-1 text-xs text-muted-foreground">
							{tr(entry.series ?? entry.kind)}
						</p>
						<h3 className="text-base font-semibold">{title}</h3>
					</div>

					<Button
						type="button"
						variant="ghost"
						size="icon-sm"
						onClick={onClose}
						aria-label={tr('close')}
					>
						<X />
					</Button>
				</header>
				<div className="ppt-template-notes">
					<p className="text-sm text-muted-foreground">
						{description} {tr((entry.series ?? entry.kind) + 'Help')}
					</p>
					{entry.palette && (
						<div className="my-3 flex gap-1">
							{entry.palette.map((color, i) => (
								<span
									className="size-5 rounded-full border"
									title={color}
									key={i}
									style={{ backgroundColor: color }}
								/>
							))}
						</div>
					)}
					{paired && (
						<p className="text-xs text-muted-foreground">
							{tr('paired')} · {paired}
						</p>
					)}
				</div>
				<footer className="ppt-template-actions">
					{images.length > 1 && (
						<div className="flex items-center justify-between gap-2 text-xs tabular-nums">
							<Button
								type="button"
								variant="ghost"
								size="icon-sm"
								aria-label={tr('prev')}
								disabled={!page}
								onClick={() => go(page - 1)}
							>
								<ChevronLeft />
							</Button>
							<span>
								{page + 1} / {images.length}
							</span>
							<Button
								type="button"
								variant="ghost"
								size="icon-sm"
								aria-label={tr('next')}
								disabled={page === images.length - 1}
								onClick={() => go(page + 1)}
							>
								<ChevronRight />
							</Button>
						</div>
					)}
					<Button
						type="button"
						className="h-10 w-full bg-foreground text-background hover:bg-foreground/90"
						data-ppt-use
						disabled={selected}
						onClick={onUse}
					>
						{action}
					</Button>
				</footer>
			</div>
		</section>
	);
}
