/**
 * The featured templates of a project, as a fan of covers: one cover is the
 * center and the only tab stop, the arrow keys and a swipe move between
 * covers, and the actions below apply to the centered one.
 *
 * Ported from the PPT Master DSH plugin's `src/BasisGallery.jsx` (MIT).
 */

import { useRef, type CSSProperties, type KeyboardEvent, type Touch, type TouchEvent } from 'react';

import { format, kindName, type Strings } from './i18n';
import { samplePages } from './launcherSelection';
import type { CatalogItem, ConfirmFields } from './types';
import { Button } from './ui';

type BasisGalleryProps = {
	items: CatalogItem[];
	/** Whether the card opened with this fan as the place to act. */
	focusActive: boolean;
	activeKey: string;
	setActive: (key: string) => void;
	template: ConfirmFields['template'];
	busy: boolean;
	t: Strings;
	onSelect: (item: CatalogItem) => void;
	onDetails: (item: CatalogItem) => void;
};

export function BasisGallery({
	items,
	focusActive,
	activeKey,
	setActive,
	template,
	busy,
	t,
	onSelect,
	onDetails,
}: BasisGalleryProps) {
	const centerButton = useRef<HTMLButtonElement>(null);
	const touchStart = useRef<Touch | TouchEvent<HTMLElement>['touches'][number] | null>(null);
	const suppressClick = useRef(false);
	const keys = template?.selection_keys || [];
	const index = Math.max(
		0,
		items.findIndex((item) => item.key === activeKey),
	);
	const active = items[index];
	const selected = Boolean(active && keys.includes(active.key));
	const previous = active && keys.find((key) => key !== active.key);
	const step = (delta: number) =>
		setActive(items[(index + delta + items.length) % items.length].key);

	function move(event: KeyboardEvent<HTMLElement>) {
		if (busy || items.length < 2) return;
		if (event.key === 'ArrowLeft') step(-1);
		else if (event.key === 'ArrowRight') step(1);
		else if (event.key === 'Home') setActive(items[0].key);
		else if (event.key === 'End') setActive(items.at(-1)?.key ?? '');
		else return;
		event.preventDefault();
		requestAnimationFrame(() => centerButton.current?.focus());
	}

	return (
		<section className="ppt-master-basis">
			{active ? (
				<>
					<div
						className="ppt-master-fan"
						role="group"
						aria-label={t.catalogTitle}
						onKeyDown={move}
						onTouchStart={(event: TouchEvent<HTMLDivElement>) => {
							suppressClick.current = false;
							touchStart.current =
								event.touches.length === 1 ? event.touches[0] : null;
						}}
						onTouchCancel={() => {
							touchStart.current = null;
						}}
						onTouchEnd={(event: TouchEvent<HTMLDivElement>) => {
							const start = touchStart.current;
							touchStart.current = null;
							if (!start || busy || items.length < 2) return;
							const dx = event.changedTouches[0].clientX - start.clientX;
							const dy = event.changedTouches[0].clientY - start.clientY;
							if (Math.abs(dx) > 45 && Math.abs(dx) > Math.abs(dy) * 1.4) {
								suppressClick.current = true;
								step(dx < 0 ? 1 : -1);
							}
						}}
						onClickCapture={(event) => {
							if (suppressClick.current && event.detail !== 0)
								event.stopPropagation();
							suppressClick.current = false;
						}}
						onPointerDown={() => {
							suppressClick.current = false;
						}}
					>
						{items.map((item, i) => {
							const half = Math.floor(items.length / 2);
							const delta = ((i - index + items.length + half) % items.length) - half;
							const distance = Math.abs(delta);
							const center = i === index;
							const sample = samplePages(item)[0];
							return (
								<button
									key={item.key}
									ref={center ? centerButton : undefined}
									type="button"
									disabled={busy}
									tabIndex={center ? 0 : -1}
									data-ppt-master-focus={focusActive && center ? '' : undefined}
									data-featured-key={item.key}
									data-center={center}
									aria-current={center ? 'true' : undefined}
									aria-label={`${item.label} · ${kindName(t, item.kind)}`}
									style={
										{
											'--d': delta,
											'--angle': `${delta * 6}deg`,
											'--rise': `${distance * 10}px`,
											'--scale': 1 - distance * 0.065,
											zIndex: items.length - distance,
										} as CSSProperties
									}
									onClick={() => (center ? onDetails(item) : setActive(item.key))}
								>
									{sample ? (
										<img src={sample} alt="" draggable="false" />
									) : (
										<span className="ppt-master-cover-missing">
											<strong>{item.label}</strong>
											<span>{t.noCover}</span>
										</span>
									)}
								</button>
							);
						})}
					</div>
					{items.length > 1 && (
						<div className="ppt-master-switcher" onKeyDown={move}>
							<Button
								disabled={busy}
								aria-label={t.prevTemplate}
								onClick={() => step(-1)}
							>
								‹
							</Button>
							<span className="ppt-master-dots">
								{items.map((item, i) => (
									<button
										key={item.key}
										type="button"
										disabled={busy}
										aria-label={item.label}
										aria-current={i === index ? 'true' : undefined}
										onClick={() => setActive(item.key)}
									/>
								))}
							</span>
							<span>
								{index + 1} / {items.length}
							</span>
							<Button
								disabled={busy}
								aria-label={t.nextTemplate}
								onClick={() => step(1)}
							>
								›
							</Button>
						</div>
					)}
					<div className="ppt-master-basis-info">
						<div aria-live="polite">
							<h3>{active.label}</h3>
							<p>{kindName(t, active.kind)}</p>
							{active.summary && <p>{active.summary}</p>}
							{previous && (
								<p>
									{format(t.previousTemplate, {
										name:
											template?.labels?.[previous] ||
											previous.split(':').at(-1),
									})}
								</p>
							)}
						</div>
						<div className="ppt-master-row">
							<Button
								primary
								disabled={busy || selected}
								onClick={() => {
									onSelect(active);
									centerButton.current?.focus({ preventScroll: true });
								}}
							>
								{selected ? t.selected : t.chooseTemplate}
							</Button>
							<Button
								disabled={busy}
								data-featured-details
								onClick={() => onDetails(active)}
							>
								{t.viewDetails}
							</Button>
						</div>
					</div>
				</>
			) : (
				<p className="ppt-master-hint">{t.emptyFeatured}</p>
			)}
		</section>
	);
}
