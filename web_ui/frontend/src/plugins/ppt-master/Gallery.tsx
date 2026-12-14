/**
 * The template gallery: every workspace template the skill serves, a page at
 * a time, with the picker's actions in the card's bar. Browsing only
 * previews; “use” is what adds a template to the request.
 *
 * Ported from the PPT Master DSH plugin's `src/Gallery.jsx` (MIT).
 */

import { useRef, useState, type FormEvent, type KeyboardEvent } from 'react';

import { type ConfirmAction, type ConfirmDetail, type ConfirmPanel } from './confirmLoop';
import { format, kindName, type Strings } from './i18n';
import { samplePages } from './launcherSelection';
import type { CatalogItem, ConfirmFields } from './types';
import { Button, Check, Notice } from './ui';

const KINDS = ['brand', 'style', 'layout', 'deck'];

const NO_PANEL: ConfirmPanel = {
	kind: 'all',
	query: '',
	offset: 0,
	limit: 0,
	total: 0,
	items: [],
	entry: undefined,
	origin: 'template:all',
};

type GalleryProps = {
	detail: ConfirmDetail;
	t: Strings;
	draft: ConfirmFields;
	busy: boolean;
	onSelect: (item: CatalogItem) => void;
	onNavigate: (action: ConfirmAction) => void;
	preview: CatalogItem | null;
	showPreview: (item: CatalogItem) => void;
	closePreview: () => void;
};

export function Gallery({
	detail,
	t,
	draft,
	busy,
	onSelect,
	onNavigate,
	preview,
	showPreview,
	closePreview,
}: GalleryProps) {
	const panel = detail.panel ?? NO_PANEL;
	const items = panel.items || [];
	const [query, setQuery] = useState(panel.query || '');
	const selectedKeys = draft.template?.selection_keys || [];
	const kind = panel.kind || 'all';
	const go = (nextKind: string, nextQuery: string, offset: number) =>
		onNavigate({ action: 'catalog', kind: nextKind, query: nextQuery, offset });

	const range = items.length ? `${panel.offset + 1}–${panel.offset + items.length}` : '0';

	const counts =
		detail.model && 'template' in detail.model ? detail.model.template?.counts : undefined;
	const kinds = [
		{ id: 'all', label: t.allKinds },
		...KINDS.filter((id) => counts?.[id] !== 0 || kind === id).map((id) => ({
			id,
			label: kindName(t, id),
		})),
	];
	const composing = useRef(false);
	if (preview) {
		const old = selectedKeys.find((key) => key !== preview.key);
		const chosen = selectedKeys.includes(preview.key);
		const samples = samplePages(preview);
		return (
			<section className="ppt-master-detail">
				{samples.length ? (
					samples.map((sample, i) => (
						<img
							key={sample}
							src={sample}
							alt={preview.label + ' · ' + (i + 1)}
							loading="lazy"
						/>
					))
				) : (
					<p>{t.noCover}</p>
				)}
				<p>{kindName(t, preview.kind)}</p>
				<h3>{preview.label}</h3>
				{preview.summary && <p>{preview.summary}</p>}
				{old && (
					<p>
						{format(t.previousTemplate, {
							name: draft.template?.labels?.[old] || old.split(':').at(-1),
						})}
					</p>
				)}
				<Button
					primary
					disabled={busy || chosen}
					data-choose-template
					onClick={() => {
						onSelect(preview);
						closePreview();
					}}
				>
					{chosen ? t.selected : t.chooseTemplate}
				</Button>
			</section>
		);
	}
	return (
		<div data-ppt-master-view="gallery" data-ppt-master-kind={kind} aria-busy={busy}>
			<div className="ppt-master-toolbar" data-ppt-master-toolbar>
				<label className="ppt-master-kind-select">
					<select
						aria-label={t.kindLabel}
						data-ppt-master-focus={detail.focus === 'catalog' ? '' : undefined}
						value={kind}
						disabled={busy}
						onChange={(event) => go(event.target.value, panel.query, 0)}
						data-ppt-master-kind-select
					>
						{kinds.map((item) => (
							<option key={item.id} value={item.id}>
								{item.label}
							</option>
						))}
					</select>
				</label>
				<form
					className="ppt-master-search"
					data-ppt-master-search
					onSubmit={(event: FormEvent<HTMLFormElement>) => {
						event.preventDefault();
						if (!busy && !composing.current && query.trim() !== panel.query)
							go(kind, query.trim(), 0);
					}}
				>
					<input
						type="search"
						className="ppt-master-input"
						aria-label={t.search}
						placeholder={t.search}
						value={query}
						disabled={busy}
						onCompositionStart={() => {
							composing.current = true;
						}}
						onCompositionEnd={() => {
							composing.current = false;
						}}
						onKeyDown={(event: KeyboardEvent<HTMLInputElement>) => {
							if (
								event.key === 'Enter' &&
								(event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229)
							)
								event.preventDefault();
						}}
						onChange={(event) => setQuery(event.target.value)}
					/>
					<button
						type="submit"
						className="ppt-master-btn"
						disabled={busy || query.trim() === panel.query}
					>
						{t.search}
					</button>
				</form>
			</div>

			{panel.retry && (
				<Button
					disabled={busy}
					onClick={() => onNavigate({ action: 'catalog', ...panel.retry })}
				>
					{t.retry}
				</Button>
			)}
			<p className="ppt-master-mono" data-ppt-master-range>
				{range} / {panel.total}
			</p>

			{items.length ? (
				<div className="ppt-master-gallery" data-ppt-master-grid>
					{items.map((item) => {
						const pressed = selectedKeys.includes(item.key);
						const sample = samplePages(item)[0];
						return (
							<button
								type="button"
								key={item.key}
								className="ppt-master-tile"
								data-selected={pressed}
								aria-label={`${item.label} · ${kindName(t, item.kind)}${pressed ? ` · ${t.selected}` : ''}`}
								disabled={busy}
								data-ppt-master-template={item.key}
								onClick={() => showPreview(item)}
							>
								<Check />
								{sample ? (
									<img src={sample} alt="" loading="lazy" />
								) : (
									<span className="ppt-master-ph">{t.noCover}</span>
								)}
								<strong>{item.label}</strong>
								<span>
									{kindName(t, item.kind)}
									{pressed && ` · ${t.selected}`}
								</span>
							</button>
						);
					})}
				</div>
			) : panel.retry ? null : (
				<Notice>
					<p>
						{panel.query ? format(t.emptyWithQuery, { query: panel.query }) : t.empty}
					</p>
					{panel.query ? (
						<p>
							<Button
								small
								disabled={busy}
								onClick={() => {
									setQuery('');
									go(kind, '', 0);
								}}
								data-ppt-master-clear-search
							>
								{t.clearSearch}
							</Button>
						</p>
					) : null}
				</Notice>
			)}

			{panel.total > panel.limit && (
				<div className="ppt-master-row-between" data-ppt-master-pager>
					<span className="ppt-master-row">
						<Button
							small
							disabled={busy || !panel.offset}
							onClick={() =>
								go(kind, panel.query, Math.max(0, panel.offset - panel.limit))
							}
						>
							{t.prev}
						</Button>
						<Button
							small
							disabled={busy || panel.offset + items.length >= panel.total}
							onClick={() => go(kind, panel.query, panel.offset + panel.limit)}
						>
							{t.next}
						</Button>
					</span>
				</div>
			)}
		</div>
	);
}

/** The gallery's two ways out, for the card's bar: what is picked here is what “use” means. */
export function GalleryActions({
	t,
	busy,
	picked,
	onNavigate,
}: {
	t: Strings;
	busy: boolean;
	/** How many templates are picked: “use” needs at least one. */
	picked: number;
	onNavigate: (action: ConfirmAction) => void;
}) {
	return (
		<>
			<Button
				disabled={busy}
				onClick={() => onNavigate({ action: 'back', restore: true })}
				data-ppt-master-cancel
			>
				{t.cancel}
			</Button>
			<Button
				primary
				disabled={busy || !picked}
				onClick={() => onNavigate({ action: 'back' })}
				data-ppt-master-use-selected
			>
				{t.useSelected}
			</Button>
		</>
	);
}
