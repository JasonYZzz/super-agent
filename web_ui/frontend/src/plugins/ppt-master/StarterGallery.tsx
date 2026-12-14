import { useQuery } from '@tanstack/react-query';
import { Check, ChevronLeft, ChevronRight, Eye, Presentation, Search, X } from 'lucide-react';
import { type RefObject, useRef, useState } from 'react';

import { strings } from './i18n';
import {
	emptySelection,
	samplePages,
	type Entry,
	type StarterSelection,
} from './launcherSelection';
import { TemplatePreview } from './TemplatePreview';
import { client, getBaseUrl, getUserId } from '@/api/client';
import { Button } from '@/components/ui/button';
import { useTranslation } from '@/i18n/useI18n';

const kinds = ['dashi', 'brandTheme', 'deck', 'layout', 'brand', 'style'];
const pageSize = 9;

export function StarterGallery({
	searchRef,
	selected,
	onSelect,
}: {
	selected: StarterSelection;
	searchRef: RefObject<HTMLInputElement | null>;
	onSelect: (selection: StarterSelection) => void;
}) {
	const { t, i18n } = useTranslation();
	const zh = i18n.language.startsWith('zh');
	const words = strings(i18n.language);
	const [conflict, setConflict] = useState<StarterSelection | null>(null);
	const [section, setSection] = useState<'library' | 'visual'>('library');
	const [filter, setFilter] = useState('all');
	const [query, setQuery] = useState('');
	const [page, setPage] = useState(0);
	const [detail, setDetail] = useState<Entry | null>(null);
	const library = useQuery({
		queryKey: ['ppt-catalog', getBaseUrl(), getUserId()],
		queryFn: () =>
			client.get<Entry[]>('/plugins/ppt-master/catalog', undefined, { silent: true }),
		staleTime: 60_000,
	});
	const entries = library.data || [];
	const label = (item: Entry) =>
		zh ? item.label : item.label_en || item.id.replaceAll('-', ' ');
	const summary = (item: Entry) => (zh ? item.summary : item.summary_en || item.summary);
	const tr = (key: string) => t('pptLauncher.' + key);
	const inSection = entries.filter((item) => (item.kind === 'visual') === (section === 'visual'));
	const matches = inSection.filter(
		(item) =>
			(section === 'visual' || filter === 'all' || filter === (item.series ?? item.kind)) &&
			[item.id, item.subject, item.label, item.label_en, item.summary, item.summary_en]
				.join(' ')
				.toLowerCase()
				.includes(query.trim().toLowerCase()),
	);
	const showFree = section === 'library' && filter === 'all' && !query.trim();
	const tiles = showFree ? [null, ...matches] : matches;
	const last = Math.max(0, Math.ceil(tiles.length / pageSize) - 1);
	const current = Math.min(page, last);
	const previous = detail?.kind === 'visual' ? selected.visual : selected.template;
	const freeDesign = !!selected.free;
	const opener = useRef<HTMLButtonElement>(null);
	const paired = entries.find((i) => i.id === detail?.rendering && i.kind === 'visual');
	function selectEntry(item: Entry) {
		const next =
			item.kind === 'visual'
				? { ...selected, visual: item }
				: { template: item, visual: selected.visual };
		if (next.template?.kind === 'deck' && next.visual) {
			setConflict(next);
			return;
		}
		onSelect(next);
	}
	function closePreview(use: boolean) {
		if (use && detail) selectEntry(detail);
		setDetail(null);
		requestAnimationFrame(() => {
			const target = use ? document.getElementById('chat-message-input') : opener.current;
			target?.focus({ preventScroll: true });
			target?.scrollIntoView({ block: 'nearest' });
		});
	}
	if (conflict)
		return (
			<section className="flex flex-col gap-3 p-4" role="alert">
				<p>{words.planConflict}</p>
				<Button
					onClick={() => {
						onSelect({ template: conflict.template });
						setConflict(null);
					}}
				>
					{words.planKeep} · {label(conflict.template!)}
				</Button>
				<Button
					variant="outline"
					onClick={() => {
						onSelect({ free: true, visual: conflict.visual });
						setConflict(null);
					}}
				>
					{words.useFree} · {label(conflict.visual!)}
				</Button>
				<Button variant="ghost" onClick={() => setConflict(null)}>
					{words.backResults}
				</Button>
			</section>
		);
	return (
		<section
			data-preview-open={!!detail}
			aria-label={tr('gallery')}
			className="w-full min-w-0 shrink-0 space-y-3 pb-3"
		>
			<div className="flex items-center gap-5 border-b">
				{(['library', 'visual'] as const).map((s) => (
					<button
						key={s}
						type="button"
						aria-pressed={section === s}
						className="border-b-2 border-transparent py-2 text-sm text-muted-foreground aria-pressed:border-foreground aria-pressed:font-medium aria-pressed:text-foreground"
						onClick={() => {
							setDetail(null);
							setSection(s);
							setPage(0);
							setQuery('');
						}}
					>
						{tr(s)}{' '}
						<span className="text-xs tabular-nums">
							{
								entries.filter((i) => (i.kind === 'visual') === (s === 'visual'))
									.length
							}
						</span>
					</button>
				))}
			</div>
			<div className="flex flex-wrap items-center gap-2">
				{section === 'library' &&
					[
						'all',
						...kinds.filter((kind) =>
							entries.some((item) => (item.series ?? item.kind) === kind),
						),
					].map((k) => (
						<button
							type="button"
							key={k}
							aria-pressed={filter === k}
							className="rounded-full px-2.5 py-1 text-xs text-muted-foreground aria-pressed:bg-muted aria-pressed:text-foreground"
							onClick={() => {
								setDetail(null);
								setFilter(k);
								setPage(0);
							}}
						>
							{tr(k)}
						</button>
					))}
				<label className="flex min-w-32 flex-1 items-center gap-1.5 rounded-lg border px-2 py-1">
					<Search className="size-3.5 text-muted-foreground" />
					<input
						ref={searchRef}
						className="w-full bg-transparent text-sm"
						aria-label={tr('search')}
						placeholder={tr('search')}
						value={query}
						onChange={(e) => {
							setDetail(null);
							setQuery(e.target.value);
							setPage(0);
						}}
					/>
				</label>
			</div>
			{library.isPending && <p role="status">{tr('loading')}</p>}
			{library.isError && (
				<Button variant="outline" onClick={() => void library.refetch()}>
					{tr('retry')}
				</Button>
			)}
			{library.isSuccess && !matches.length && (
				<p role="status" className="py-4 text-sm text-muted-foreground">
					{tr('noMatches')}
				</p>
			)}
			<div hidden={!!detail}>
				<div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
					{tiles.slice(current * pageSize, (current + 1) * pageSize).map((item) => {
						if (!item)
							return (
								<button
									type="button"
									key="free"
									aria-pressed={freeDesign}
									className="min-w-0 self-start text-left"
									onClick={() =>
										onSelect({
											free: true,
											visual: selected.visual,
										})
									}
								>
									<span className="ppt-free-cover flex aspect-video items-center justify-center rounded-lg border">
										{freeDesign ? (
											<span className="rounded-full bg-black/55 px-3 py-1 text-xs text-white">
												✓ {tr('selected')}
											</span>
										) : (
											<Presentation
												aria-hidden="true"
												className="size-6 text-slate-600"
											/>
										)}
									</span>
									<span className="mt-1.5 block text-sm font-medium">
										{tr('free')}
									</span>
								</button>
							);
						const src = samplePages(item)[0];
						const chosen =
							(item.kind === 'visual' ? selected.visual : selected.template)?.key ===
							item.key;
						return (
							<div key={item.key} className="relative min-w-0">
								<button
									type="button"
									data-ppt-entry={item.key}
									aria-pressed={chosen}
									onClick={() => selectEntry(item)}
									className="block w-full min-w-0 rounded-lg text-left outline-offset-2"
								>
									<span className="relative flex aspect-video items-center justify-center overflow-hidden rounded-lg border bg-muted/40">
										{src ? (
											<img
												src={src}
												alt=""
												loading="lazy"
												className="h-full w-full object-contain"
											/>
										) : (
											<span className="text-xs">{tr('noCover')}</span>
										)}
										{chosen && (
											<span className="absolute inset-0 flex items-center justify-center gap-1.5 bg-black/50 text-sm font-medium text-white">
												<Check className="size-4 rounded-full bg-white p-0.5 text-black" />
												{tr('selected')}
											</span>
										)}
									</span>
									<span className="mt-1.5 block truncate text-sm font-medium">
										{label(item)}
									</span>
									<span className="block truncate text-xs text-muted-foreground">
										{tr(item.series ?? item.kind)}
										{item.pages?.length
											? ' · ' +
												t('pptLauncher.pageCount', { n: item.pages.length })
											: ''}
									</span>
								</button>
								<button
									type="button"
									className="absolute top-1.5 right-1.5 grid size-8 place-items-center rounded-full border bg-background/95 text-foreground"
									aria-label={t('pptLauncher.previewEntry', {
										name: label(item),
									})}
									title={t('pptLauncher.previewEntry', { name: label(item) })}
									onClick={(event) => {
										opener.current = event.currentTarget;
										setDetail(item);
									}}
								>
									<Eye className="size-4" />
								</button>
							</div>
						);
					})}
				</div>
				<div className="mt-2 flex justify-end">
					{last > 0 && (
						<div className="flex items-center gap-2 text-xs">
							<Button
								size="icon-sm"
								variant="ghost"
								aria-label={tr('prev')}
								disabled={!current}
								onClick={() => setPage(current - 1)}
							>
								<ChevronLeft />
							</Button>
							{current + 1} / {last + 1}
							<Button
								size="icon-sm"
								variant="ghost"
								aria-label={tr('next')}
								disabled={current >= last}
								onClick={() => setPage(current + 1)}
							>
								<ChevronRight />
							</Button>
						</div>
					)}
				</div>
				{(selected.template || selected.visual || freeDesign) && (
					<div className="flex flex-wrap items-center gap-2 text-xs" aria-live="polite">
						{freeDesign && <span>{tr('free')}</span>}
						{(['template', 'visual'] as const).map((slot) => {
							const item = selected[slot];
							return (
								item && (
									<button
										type="button"
										key={slot}
										aria-label={tr('remove') + ' ' + label(item)}
										onClick={() => onSelect({ ...selected, [slot]: undefined })}
										className="flex items-center gap-1 rounded-full border bg-background px-2 py-1"
									>
										{tr(item.series ?? item.kind)} · {label(item)}
										<X className="size-3" />
									</button>
								)
							);
						})}
						<button
							type="button"
							className="ms-auto text-muted-foreground underline"
							onClick={() => onSelect(emptySelection)}
						>
							{tr('reset')}
						</button>
					</div>
				)}
			</div>
			{detail && (
				<TemplatePreview
					key={detail.key}
					entry={detail}
					title={label(detail)}
					description={summary(detail)}
					paired={paired ? label(paired) : detail.rendering}
					action={
						previous?.key === detail.key
							? tr('selected')
							: tr(detail.kind === 'visual' ? 'useVisual' : 'use')
					}
					selected={previous?.key === detail.key}
					onClose={() => closePreview(false)}
					onUse={() => closePreview(true)}
				/>
			)}
		</section>
	);
}
