/**
 * Stage 2's design choice: one of the recommended directions, or any catalog
 * style laid over it, with the palette and rendering that follow. Below it,
 * whether AI pictures are wanted, which pictures the deck requires, and how
 * they are drawn.
 *
 * Ported from the PPT Master DSH plugin's `src/DesignStudio.jsx` (MIT).
 */

import { useId, useRef, useState, type CSSProperties, type Touch, type TouchEvent } from 'react';

import { directionStyle } from './confirmLoop';
import { effectivePaletteSource } from './confirmModel';
import { useRoving } from './focus';
import type { Strings } from './i18n';
import type { ConfirmFields, RequiredAsset, Stage2Model, StylePreview } from './types';
import { Button, Check, Section, Swatches } from './ui';

type Update = (patch: Partial<ConfirmFields>) => void;

type StyleStudioProps = {
	model: Stage2Model;
	draft: ConfirmFields;
	update: Update;
	t: Strings;
	busy: boolean;
	labels: Record<string, string>;
};

export function StyleStudio({ model, draft, update, t, busy, labels }: StyleStudioProps) {
	const [panel, setPanel] = useState<'gallery' | 'sample' | null>(null);
	const panelId = useId();
	const galleryButton = useRef<HTMLButtonElement>(null);
	const sampleButton = useRef<HTMLButtonElement>(null);
	const radios = useRef<(HTMLElement | null)[]>([]);
	const touch = useRef<Touch | TouchEvent<HTMLElement>['touches'][number] | null>(null);
	const entries =
		model.design_version >= 2 ? (model.visual_styles || []).filter((item) => item.cover) : [];
	const candidates = model.directions.candidates;
	const active = draft.direction ?? 0;
	const direction = candidates[active];
	const selected = entries.find((item) => item.id === draft.visual_style_override);
	const covers = candidates.map((_, i) =>
		i === active && selected ? selected : directionStyle(model, i),
	);
	const current = covers[active];
	const seen = new Set([current?.cover]);
	const visible = covers.map((cover, i) => {
		if (i === active) return true;
		if (!cover?.cover || seen.has(cover.cover)) return false;
		seen.add(cover.cover);
		return true;
	});
	const source = effectivePaletteSource(model, draft);
	const palette = source === 'sample' ? selected?.palette : direction?.palette;
	const defaults = {
		visual_style_override: '',
		palette_source: '',
		...(draft.rendering_override === 'direction' ? { rendering_override: '' } : {}),
	};

	function choose(index: number) {
		if (busy || index === active) return;
		setPanel(null);
		update({
			direction: index,
			...(model.design_version >= 2 ? defaults : {}),
			...(candidates[index].locked_rendering ? { rendering_override: '' } : {}),
		});
	}
	const step = (delta: number) =>
		choose((active + delta + candidates.length) % candidates.length);
	const move = useRoving(candidates.length, active, choose, radios);
	function closePanel() {
		const trigger = panel === 'gallery' ? galleryButton : sampleButton;
		setPanel(null);
		requestAnimationFrame(() => trigger.current?.focus());
	}
	function applyStyle(item: StylePreview) {
		if (busy) return;
		closePanel();
		if (item.id === selected?.id) return;
		update({
			visual_style_override: item.id,
			palette_source: item.palette ? draft.palette_source || 'sample' : '',
		});
	}

	return (
		<Section>
			<div className="ppt-master-row-between ppt-master-direction-header">
				<div className="ppt-master-row">
					<h3 className="ppt-master-sec-title">{t.directionsLabel}</h3>
					<span className="ppt-master-hint">
						{visible.every(Boolean) ? t.directionsHint : t.styleSample}
					</span>
				</div>
				<div className="ppt-master-row">
					<Button disabled={busy} aria-label={t.prevDirection} onClick={() => step(-1)}>
						‹
					</Button>
					<span>
						{active + 1} / {candidates.length}
					</span>
					<Button disabled={busy} aria-label={t.nextDirection} onClick={() => step(1)}>
						›
					</Button>
					{entries.length > 0 && (
						<Button
							disabled={busy}
							buttonRef={galleryButton}
							aria-controls={panelId}
							aria-expanded={panel === 'gallery'}
							onClick={() => setPanel(panel === 'gallery' ? null : 'gallery')}
						>
							{t.allStyles} ({entries.length})
						</Button>
					)}
				</div>
			</div>
			<div
				className="ppt-master-cover-fan"
				hidden={!!panel}
				onKeyDown={move}
				onTouchStart={(event: TouchEvent<HTMLDivElement>) => {
					touch.current = event.touches.length === 1 ? event.touches[0] : null;
				}}
				onTouchCancel={() => {
					touch.current = null;
				}}
				onTouchEnd={(event: TouchEvent<HTMLDivElement>) => {
					const start = touch.current;
					touch.current = null;
					if (!start) return;
					const dx = event.changedTouches[0].clientX - start.clientX;
					const dy = event.changedTouches[0].clientY - start.clientY;
					if (Math.abs(dx) > Math.max(40, Math.abs(dy) * 1.4)) {
						event.preventDefault();
						step(dx < 0 ? 1 : -1);
					}
				}}
			>
				{candidates.map((item, i) => {
					if (!visible[i]) return null;
					const center = i === active;
					const cover = covers[i];
					const offset = ((i - active + candidates.length + 1) % candidates.length) - 1;
					return (
						<button
							key={item.id}
							type="button"
							data-center={center}
							style={{ '--offset': offset } as CSSProperties}
							disabled={busy || (center && !cover)}
							tabIndex={center ? 0 : -1}
							ref={center ? sampleButton : undefined}
							aria-expanded={center && cover ? panel === 'sample' : undefined}
							aria-controls={center && cover ? panelId : undefined}
							aria-label={
								center && cover
									? panel === 'sample'
										? t.hideSample
										: t.enlargeSample
									: item.name
							}
							onClick={() =>
								center ? setPanel(panel === 'sample' ? null : 'sample') : choose(i)
							}
						>
							{cover ? (
								<img
									src={cover.cover || undefined}
									alt={cover.label}
									draggable="false"
								/>
							) : (
								<span className="ppt-master-cover-missing">
									{item.name} · {t.noCover}
								</span>
							)}
						</button>
					);
				})}
			</div>
			<div
				id={panelId}
				hidden={!panel}
				className="ppt-master-style-panel"
				onKeyDown={(e) => {
					if (e.key === 'Escape') {
						e.stopPropagation();
						closePanel();
					}
				}}
			>
				{panel && (
					<div className="ppt-master-row-between">
						<strong>
							{panel === 'gallery' && current
								? t.selected + ' · ' + current.label
								: panel === 'gallery'
									? t.allStyles
									: current?.label}
						</strong>
						<Button small onClick={closePanel}>
							{panel === 'gallery' ? t.collapseStyles : t.hideSample}
						</Button>
					</div>
				)}
				{panel === 'gallery' && (
					<div className="ppt-master-style-grid">
						{entries.map((item) => (
							<button
								key={item.id}
								type="button"
								className="ppt-master-tile"
								aria-pressed={current?.id === item.id}
								data-ppt-style={item.id}
								data-selected={current?.id === item.id}
								disabled={busy}
								onClick={() => applyStyle(item)}
							>
								<img src={item.cover || undefined} loading="lazy" alt="" />
								<strong>{item.label}</strong>
								<Check />
							</button>
						))}
					</div>
				)}
				{panel === 'sample' && current?.cover && (
					<img
						className="ppt-master-inline-sample"
						src={current.cover}
						alt={current.label}
					/>
				)}
			</div>

			<div
				className="ppt-master-directions"
				role="radiogroup"
				aria-label={labels.sec_design_directions}
				onKeyDown={move}
				data-ppt-master-directions
			>
				{candidates.map((item, i) => (
					<button
						type="button"
						key={item.id}
						role="radio"
						aria-checked={i === active}
						ref={(node) => {
							radios.current[i] = node;
						}}
						disabled={busy}
						tabIndex={i === active ? 0 : -1}
						className="ppt-master-card ppt-master-direction"
						data-ppt-master-direction={i}
						onClick={() => choose(i)}
					>
						<span className="ppt-master-card-name">{item.name}</span>
						{item.recommended && (
							<span className="ppt-master-badge">{labels.recommended}</span>
						)}
						<Check />
					</button>
				))}
			</div>
			<div className="ppt-master-direction-info" aria-live="polite">
				<div className="ppt-master-row">
					<strong>
						{t.selected} · {current?.label || direction?.name}
					</strong>
					<Swatches palette={palette} />
					{selected && (
						<Button disabled={busy} onClick={() => update(defaults)}>
							{t.followDirection}
						</Button>
					)}
				</div>
				{direction?.note && <p className="ppt-master-card-note">{direction.note}</p>}
				{selected?.palette && (
					<div className="ppt-master-row">
						<Button
							disabled={busy || direction.keep_palette}
							pressed={source === 'sample'}
							onClick={() => update({ palette_source: 'sample' })}
						>
							{t.samplePalette}
						</Button>
						<Button
							disabled={busy}
							pressed={source === 'direction'}
							onClick={() => update({ palette_source: 'direction' })}
						>
							{t.keepPalette}
						</Button>
					</div>
				)}
			</div>
		</Section>
	);
}

type ImageIntentProps = {
	model: Stage2Model;
	draft: ConfirmFields;
	update: Update;
	t: Strings;
	busy: boolean;
	setUsage: (next: string[], extra?: Partial<ConfirmFields>) => void;
};

export function ImageIntent({ model, draft, update, t, busy, setUsage }: ImageIntentProps) {
	const usesAi = (draft.image_usage || []).includes('ai');
	const mode = usesAi ? draft.ai_requirement : 'off';
	const rows = draft.required_assets || [];
	const [showRenderings, setShowRenderings] = useState(false);
	const rendering = model.renderings.find((item) => item.id === draft.rendering_override);
	const direction = model.directions.candidates[draft.direction ?? 0];
	const strategy = direction?.image_strategy;
	const selected = model.visual_styles.find((item) => item.id === draft.visual_style_override);
	const paired = model.renderings.find(
		(item) => item.id === (selected?.rendering || selected?.id),
	);
	const theme = effectivePaletteSource(model, draft);
	const automatic =
		theme && !direction.keep_rendering && !draft.rendering_override ? paired : null;
	const inherited =
		strategy?.name || model.renderings.find((item) => item.id === strategy?.rendering)?.label;
	const active = rendering?.id || automatic?.id || strategy?.rendering;
	function newAsset(): RequiredAsset {
		return {
			id: `ai-${Array.from(crypto.getRandomValues(new Uint8Array(12)), (v) =>
				v.toString(16).padStart(2, '0'),
			).join('')}`,
			page: 1,
			purpose: t.coverImage,
		};
	}
	function choose(value: string) {
		const sources = (draft.image_usage || []).filter((id) => id !== 'none' && id !== 'ai');
		if (value !== 'off') sources.unshift('ai');
		setUsage(sources.length ? sources : ['none'], {
			ai_requirement: value === 'required' ? 'required' : 'allowed',
			required_assets: value === 'required' && !rows.length ? [newAsset()] : rows,
		});
	}
	function patch(index: number, change: Partial<RequiredAsset>) {
		update({
			required_assets: rows.map((row, i) => (i === index ? { ...row, ...change } : row)),
		});
	}
	return (
		<Section title={t.aiPictures}>
			<div className="ppt-master-row">
				{[
					['off', t.noAi],
					['allowed', t.optionalAi],
					['required', t.requiredAi],
				].map(([id, label]) => (
					<Button
						small
						key={id}
						pressed={mode === id}
						disabled={busy}
						onClick={() => choose(id)}
					>
						{label}
					</Button>
				))}
			</div>
			{mode === 'required' && (
				<div className="ppt-master-stage">
					{rows.map((row, index) => (
						<div className="ppt-master-asset" key={row.id}>
							<label>
								{t.targetPage}
								<input
									className="ppt-master-input"
									type="number"
									min="1"
									disabled={busy}
									value={row.page || ''}
									onChange={(e) => patch(index, { page: Number(e.target.value) })}
								/>
							</label>
							<label>
								{t.imagePurpose}
								<input
									className="ppt-master-input"
									disabled={busy}
									value={row.purpose}
									onChange={(e) => patch(index, { purpose: e.target.value })}
								/>
							</label>
							<Button
								small
								disabled={busy || rows.length === 1}
								onClick={() =>
									update({ required_assets: rows.filter((_, i) => i !== index) })
								}
							>
								{t.removeAsset}
							</Button>
						</div>
					))}
					<Button
						small
						disabled={busy}
						onClick={() => update({ required_assets: [...rows, newAsset()] })}
					>
						{t.addAsset}
					</Button>
				</div>
			)}
			{usesAi && (
				<div className="ppt-master-stage">
					<div className="ppt-master-row-between">
						<strong>{t.rendering}</strong>
						<Button
							small
							disabled={busy || direction.locked_rendering}
							aria-expanded={showRenderings}
							onClick={() => setShowRenderings(!showRenderings)}
						>
							{rendering?.label || automatic?.label || inherited || t.followDirection}
						</Button>
					</div>
					{paired && !direction.locked_rendering && paired.id !== active && (
						<Button
							small
							disabled={busy}
							onClick={() =>
								update({
									rendering_override:
										theme && !direction.keep_rendering ? '' : paired.id,
								})
							}
						>
							{t.matchIllustration} · {paired.label}
						</Button>
					)}
					{showRenderings && !direction.locked_rendering && (
						<>
							<div className="ppt-master-style-grid">
								{model.renderings.map((item) => (
									<button
										key={item.id}
										type="button"
										className="ppt-master-tile"
										disabled={busy}
										aria-pressed={active === item.id}
										onClick={() => update({ rendering_override: item.id })}
									>
										{item.cover && (
											<img src={item.cover} loading="lazy" alt="" />
										)}
										<strong>{item.label}</strong>
									</button>
								))}
							</div>
							<Button
								small
								disabled={busy}
								onClick={() => {
									update({ rendering_override: theme ? 'direction' : '' });
									setShowRenderings(false);
								}}
							>
								{t.followDirection}
							</Button>
						</>
					)}
				</div>
			)}
		</Section>
	);
}
