import { useRef, useState } from 'react';

import { useRoving } from './focus';
import type { Strings } from './i18n';
import { samplePages } from './launcherSelection';
import type { ConfirmFields, Stage2Model } from './types';
import { Button, Section, Check } from './ui';

export function TemplatePlan({
	model,
	draft,
	update,
	t,
	busy,
	reselect,
	labels,
}: {
	model: Stage2Model;
	draft: ConfirmFields;
	update: (patch: Partial<ConfirmFields>) => void;
	t: Strings;
	busy: boolean;
	reselect: () => void;
	labels: Record<string, string>;
}) {
	const context = model.template_context!;
	const samples = samplePages(context);
	const [page, setPage] = useState(0);
	const [failed, setFailed] = useState<string[]>([]);
	const dialog = useRef<HTMLDialogElement>(null);
	const [changing, setChanging] = useState(false);
	const choices = model.directions.candidates;
	const active = draft.direction ?? model.directions.selected;
	const current = choices[active];
	const pages = current?.page_plan ?? [];
	const adaptations = pages.filter((row) => row.application === 'adaptive');
	const stale = String(pages.length) !== draft.page_count;
	const radios = useRef<(HTMLElement | null)[]>([]);
	function choose(index: number) {
		if (busy) return;
		const item = choices[index];
		update({
			direction: index,
			direction_id: item.id,
			...(item.locked_rendering ? { rendering_override: '' } : {}),
		});
	}
	const move = useRoving(choices.length, active, choose, radios);
	const image = samples[page];
	const pager = samples.length > 1 && (
		<div className="ppt-master-row">
			<Button
				small
				disabled={!page}
				aria-label={t.prevTemplate}
				onClick={() => setPage(page - 1)}
			>
				‹
			</Button>
			<span aria-live="polite">
				{page + 1} / {samples.length}
			</span>
			<Button
				small
				disabled={page === samples.length - 1}
				aria-label={t.nextTemplate}
				onClick={() => setPage(page + 1)}
			>
				›
			</Button>
		</div>
	);
	return (
		<>
			<Section>
				<div className="ppt-master-row-between">
					<div>
						<h3 className="ppt-master-sec-title">{context.label}</h3>
						<span className="ppt-master-hint">{t.planLocked}</span>
					</div>
					<Button small disabled={busy} onClick={() => setChanging(!changing)}>
						{t.planChange}
					</Button>
				</div>
				{changing && (
					<div role="alert" className="ppt-master-row">
						<span>{t.planConfirm}</span>
						<Button small disabled={busy} onClick={() => setChanging(false)}>
							{t.planKeep}
						</Button>
						<Button small disabled={busy} onClick={reselect}>
							{t.planChange}
						</Button>
					</div>
				)}
				{image && !failed.includes(image) ? (
					<>
						<button
							type="button"
							onKeyDown={(e) => {
								if (e.key === 'ArrowRight' && page + 1 < samples.length)
									setPage(page + 1);
								if (e.key === 'ArrowLeft' && page > 0) setPage(page - 1);
							}}
							className="ppt-plan-image"
							aria-label={t.enlargeSample}
							onClick={() => dialog.current?.showModal()}
						>
							<img
								src={image}
								alt={context.label}
								onError={() => setFailed([...failed, image])}
							/>
						</button>
						<dialog className="ppt-plan-dialog" ref={dialog}>
							<div className="ppt-master-row-between">
								{t.planSample}
								<Button onClick={() => dialog.current?.close()}>
									{t.hideSample}
								</Button>
							</div>
							<img src={image} alt={context.label} />
							{pager}
						</dialog>
					</>
				) : (
					<p className="ppt-master-hint">
						{t.planUnavailable} {context.prototypes.join(' · ')}
					</p>
				)}
				<div className="ppt-master-row-between">
					<small className="ppt-master-hint">{t.planSample}</small>
					{pager}
				</div>
			</Section>
			<Section>
				<h3 className="ppt-master-sec-title">{t.planStrategy}</h3>
				<div
					role="radiogroup"
					aria-label={t.planStrategy}
					onKeyDown={move}
					data-ppt-master-directions
					className="ppt-plan-options"
				>
					{choices.map((item, i) => (
						<button
							type="button"
							role="radio"
							aria-checked={active === i}
							ref={(node) => {
								radios.current[i] = node;
							}}
							key={item.id}
							tabIndex={active === i ? 0 : -1}
							disabled={busy}
							className="ppt-master-card ppt-master-direction"
							data-ppt-master-direction={i}
							onClick={() => choose(i)}
						>
							<span className="ppt-master-card-name">
								{item.name}{' '}
								{item.recommended && (
									<span className="ppt-master-badge">{labels.recommended}</span>
								)}
							</span>
							<span className="ppt-master-hint">
								{item.note || item.mode_behavior}
							</span>
							{active === i && <Check />}
						</button>
					))}
				</div>
			</Section>
			<Section>
				<div aria-live="polite" className="ppt-plan-list" data-page-plan>
					<h3 className="ppt-master-sec-title">
						{t.planPages} · {current?.name}
					</h3>
					{!stale && adaptations.length > 0 && (
						<p className="ppt-master-hint ppt-plan-adapt">
							{t.planAdapt} ·{' '}
							{adaptations
								.map((row) => String(row.page).padStart(2, '0') + ' ' + row.title)
								.join(' / ')}
						</p>
					)}
					{stale ? (
						<div className="ppt-master-row">
							{t.planStale}
							<Button
								small
								disabled={busy}
								onClick={() => update({ page_count: model.page_count.value })}
							>
								{t.planReset}
							</Button>
						</div>
					) : (
						pages.map((row) => (
							<div key={row.page} className="ppt-plan-line">
								<span className="ppt-master-mono">
									{String(row.page).padStart(2, '0')}
								</span>
								<div>
									<strong>{row.title}</strong>
									<div className="ppt-master-hint">
										{row.source_prototype} ·{' '}
										{row.application === 'adaptive' ? t.planAdapt : t.planReuse}
									</div>
									{row.reason && <p>{row.reason}</p>}
								</div>
							</div>
						))
					)}
				</div>
			</Section>
		</>
	);
}
