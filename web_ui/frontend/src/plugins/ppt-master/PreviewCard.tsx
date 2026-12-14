/**
 * One preview card, shaped by its purpose.
 *
 * stage: a look while production runs; "继续制作" skips the round, a budget
 *        ends the wait by itself.
 * final: the whole-deck review; a request on the card blocks "下一批" and
 *        "批准整稿" until it is sent or removed, and only "批准整稿" on the
 *        last batch lets the workflow export.
 * delivered: the exported deck; open it, report a problem, or end the view.
 *
 * A request is bound to the page that was showing when "修改第 N 页" was
 * clicked: its roster page number and file travel with it. Browsing to
 * another page never moves a request; only the request's own select does.
 *
 * Ported from the PPT Master DSH plugin's `src/PreviewCard.jsx` (MIT).
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';

import { useCardNotes } from '../notes';
import type { PluginCardProps, PluginHost, PluginOpenResult } from '../types';
import { clearDraft, previewDraftKey, readDraft, writeDraft } from './draft';
import { focusSoon, useRoving } from './focus';
import { format, hostLang, joinList, strings } from './i18n';
import type { Strings } from './i18n';
import { readPreviewArgs, usePreviewLoop } from './previewLoop';
import type { CardCarrier, FailedPage, PreviewDetail, PreviewReply } from './previewLoop';
import type { PageRequest, Purpose } from './types';
import { Button, CardShell, Notice } from './ui';
import { DocumentPreview } from '@/components/dialog/DocumentPreview';

const PURPOSE_TITLE: Record<Purpose, 'title' | 'titleFinal' | 'titleDelivered'> = {
	stage: 'title',
	final: 'titleFinal',
	delivered: 'titleDelivered',
};
const PURPOSE_LABEL: Record<Purpose, 'purposeStage' | 'purposeFinal' | 'purposeDelivered'> = {
	stage: 'purposeStage',
	final: 'purposeFinal',
	delivered: 'purposeDelivered',
};
const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
const pageNo = (slide: { index?: number }, position: number) => slide.index ?? position + 1;

/** A card action before the card attaches what the user typed. */
type CardAction =
	| { action: 'save'; draft: { page: number | null; requests: PageRequest[] } }
	| { action: 'revise'; requests: PageRequest[] }
	| { action: 'close' | 'later' | 'skip' | 'next' | 'approve' };

type OpenTarget = 'deck' | 'page';

interface ViewProps {
	detail: PreviewDetail;
	/** The parked call this card answers: what the composer passes a note under. */
	callId: string;
	carrier: CardCarrier;
	send: (reply: PreviewReply) => Promise<void>;
	readFile?: PluginHost['bridge']['readFile'];
	openFile: (path: string) => Promise<PluginOpenResult>;
}

const asRecord = (value: unknown): Record<string, unknown> | null =>
	value && typeof value === 'object' ? (value as Record<string, unknown>) : null;

const stagedRequests = (value: unknown): PageRequest[] =>
	Array.isArray(value)
		? value.flatMap((item) => {
				const row = asRecord(item);
				return row
					? [
							{
								index: typeof row.index === 'number' ? row.index : null,
								file: typeof row.file === 'string' ? row.file : null,
								text: typeof row.text === 'string' ? row.text : '',
							},
						]
					: [];
			})
		: [];

/** A page's asset state in the card's language, or the skill's own word for one it does not know. */
const assetState = (t: Strings, status: string) => {
	const words: Record<string, string> = { ...t.assetStates };
	return words[status] || status;
};

/** A Blob URL for one SVG, revoked when the slide changes or the card unmounts. */
function useSvgUrl(svg: string | null | undefined) {
	const [url, setUrl] = useState<string | null>(null);
	useEffect(() => {
		if (!svg) {
			setUrl(null);
			return undefined;
		}
		// The page is an image in its own document, never markup inside this one.
		const objectUrl = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml' }));
		setUrl(objectUrl);
		return () => URL.revokeObjectURL(objectUrl);
	}, [svg]);
	return url;
}

/** The `ppt_master_preview` card: one parked call, one card per round. */
export function PreviewCard({ host }: PluginCardProps) {
	// A card belongs to one parked call: another call, or other arguments, starts over
	// instead of inheriting the card that was on screen.
	const call = [host.plugin, host.session.sessionId, host.toolCall.id, host.toolCall.input].join(
		'\n',
	);
	return <PreviewCall key={call} host={host} input={host.toolCall.input} />;
}

function PreviewCall({ host, input }: { host: PluginHost; input: string }) {
	const args = useMemo(() => readPreviewArgs(input), [input]);
	const { detail, phase, settled, carrier, send } = usePreviewLoop(host, args);
	// Every round is a fresh card: the view keyed by the nonce starts over, as a dealt card did.
	if (!detail || phase !== 'ready') {
		const lang = detail?.lang ?? hostLang();
		const t = strings(lang);
		return (
			<CardShell
				detail={{ nonce: detail?.nonce ?? 'loading', lang }}
				view="preview"
				title={detail?.title ?? (settled === undefined ? t.loading : t.settled)}
				error={
					settled ? (
						<Notice tone="error" title={t.errorTitle}>
							<p>{settled}</p>
						</Notice>
					) : null
				}
			/>
		);
	}
	return (
		<PreviewCardView
			key={detail.nonce}
			detail={detail}
			carrier={carrier}
			send={send}
			openFile={host.bridge.openFile}
			readFile={host.bridge.readFile}
			callId={host.toolCall.id}
		/>
	);
}

function PreviewCardView({ detail, callId, carrier, send, openFile, readFile }: ViewProps) {
	const t = strings(detail.lang);
	const lang = detail.lang;
	const { preview } = detail;
	const purpose = preview.purpose;
	const slides = preview.slides;
	const failed = preview.failed;
	const delivered = preview.delivered;
	const restored = preview.draft;
	const diff = restored?.diff || null;
	const batch = preview.batch;
	const uid = `pptmaster-${String(detail.nonce).slice(0, 8)}`;
	const key = previewDraftKey(
		detail,
		purpose,
		slides.map((slide, position) => pageNo(slide, position)),
	);

	// The first mount decides where the card opens: a project draft (another
	// session's "保存并稍后继续"), else what this browser staged while the
	// user typed (a reload or a closed card), else the first page.
	const [start] = useState(() => {
		if (restored?.requests?.length)
			return { page: restored.page, requests: restored.requests, source: 'project' };
		const local = readDraft(key);
		const staged = stagedRequests(local?.requests);
		if (staged.length) {
			return {
				page: typeof local?.page === 'number' ? local.page : null,
				requests: staged,
				source: same(local?.signature, preview.signature) ? 'local' : 'local-stale',
			};
		}
		return { page: restored?.page ?? null, requests: [], source: null };
	});
	const pageAt = (index: number | null) =>
		slides.findIndex((slide, position) => pageNo(slide, position) === index);
	const [selected, setSelected] = useState(() => {
		const at = pageAt(start.page);
		return at > 0 ? at : 0;
	});
	const [requests, setRequests] = useState<PageRequest[]>(start.requests);
	const [busy, setBusy] = useState(false);
	const [busyAction, setBusyAction] = useState<string | null>(null);
	const [failure, setFailure] = useState<string | null>(null);
	const [opening, setOpening] = useState<OpenTarget | null>(null);
	const [openError, setOpenError] = useState<{ target: OpenTarget; reason: string } | null>(null);
	const sending = useRef(false);
	const addRef = useRef<HTMLButtonElement>(null);
	const errorRef = useRef<HTMLDivElement>(null);
	const tabRefs = useRef<(HTMLElement | null)[]>([]);
	const textRefs = useRef<(HTMLTextAreaElement | null)[]>([]);
	const current = slides[Math.min(selected, Math.max(0, slides.length - 1))];
	const currentIndex = current ? pageNo(current, selected) : null;
	const url = useSvgUrl(current?.svg);
	const snapshot = carrier.snapshot;
	// No countdown (an untimed preview) may arrive as undefined or null.
	const countdown = snapshot?.countdown ?? undefined;
	const held =
		countdown !== undefined &&
		snapshot.waitState !== 'counting' &&
		snapshot.waitState !== 'continued';

	const live = requests.filter((request) => request.text.trim());
	const flaggedPages = new Set([...(diff?.changed || []), ...(diff?.removed || [])]);
	const isFlagged = (request: PageRequest) =>
		Boolean(start.source === 'local-stale' && request.index != null) ||
		(request.index != null && flaggedPages.has(request.index));
	const firstFlagged = requests.findIndex((request) => isFlagged(request));

	// Typing is staged locally: a reload or a closed card must not eat it.
	useEffect(() => {
		if (requests.length)
			writeDraft(key, { page: currentIndex, requests, signature: preview.signature });
		else clearDraft(key);
	}, [key, requests, currentIndex, preview.signature]);

	async function sendAction(fields: CardAction, action: string) {
		if (sending.current) return; // a second click during a send changes nothing
		sending.current = true;
		setBusy(true);
		setBusyAction(action);
		setFailure(null);
		try {
			await send({ ...fields, nonce: detail.nonce });
			clearDraft(key);
		} catch (error) {
			setFailure(error instanceof Error && error.message ? error.message : t.failedToSend);
			setBusy(false);
			setBusyAction(null);
			sending.current = false;
		}
	}

	// Text sent from the composer while this round is on screen answers it in the user's own
	// words, and fails the way a press does: the reason shows on the card, and the next press
	// delivers the same result.
	const takeNote = useCallback(
		async (text: string) => {
			setBusy(true);
			setFailure(null);
			try {
				await send({ action: 'note', text });
				clearDraft(key);
			} catch (error) {
				setFailure(
					error instanceof Error && error.message ? error.message : t.failedToSend,
				);
				setBusy(false);
			}
		},
		[key, send, t.failedToSend],
	);
	// While one of the card's own answers is on its way, the composer's text is not its to take.
	useCardNotes(callId, !busy, takeNote);

	async function open(path: string | null | undefined, target: OpenTarget) {
		setOpening(target);
		setOpenError(null);
		const result = path ? await openFile(path) : { ok: false as const, reason: 'unavailable' };
		setOpening(null);
		if (!result.ok) setOpenError({ target, reason: result.reason });
	}

	// Editing freezes the budget: the call keeps waiting while the user
	// writes, instead of timing out under their hands.
	const engage = () => carrier.engage();
	const takeTime = () => carrier.takeTime();

	function addRequest() {
		engage();
		// The request is bound to the page on screen right now, by number and file.
		const bound = { index: currentIndex, file: current?.file ?? null };
		setRequests((previous) => [...previous, { ...bound, text: '' }]);
		const at = requests.length;
		focusSoon(() => textRefs.current[at] ?? addRef.current);
	}

	function removeRequest(index: number) {
		setRequests((previous) => previous.filter((_item, position) => position !== index));
		focusSoon(addRef.current);
	}

	function updateRequest(index: number, patch: Partial<PageRequest>) {
		setRequests((previous) =>
			previous.map((item, position) => (position === index ? { ...item, ...patch } : item)),
		);
	}

	function payloadRequests(): PageRequest[] {
		return requests
			.filter((request) => request.text.trim())
			.map((request) => ({
				index: request.index ?? null,
				file: request.file ?? null,
				text: request.text.trim(),
			}));
	}

	function fixPage(page: FailedPage) {
		// A page that cannot be previewed becomes a request to repair it; the
		// typed requests travel along so nothing typed is set aside.
		const repair: PageRequest = {
			index: page.index ?? null,
			file: page.file ?? null,
			text: format(t.fixRequest, { error: page.error }),
		};
		void sendAction({ action: 'revise', requests: [...payloadRequests(), repair] }, 'revise');
	}

	// Thumbnails are tabs: one tab stop, arrows move between pages.
	const onTabKey = useRoving(
		slides.length,
		Math.min(selected, Math.max(0, slides.length - 1)),
		(next) => {
			setSelected(next);
		},
		tabRefs,
	);

	// ---- what the card says and offers ---------------------------------------
	const warnings = slides.flatMap((slide, position) =>
		(slide.warnings || []).map((warning) => ({
			position,
			text: [
				warning.icon ? `icon ${warning.icon}` : '',
				warning.image ? `image ${warning.image}` : '',
				warning.reason,
			]
				.filter(Boolean)
				.join(': '),
		})),
	);
	const fileName = delivered
		? (delivered.openable || delivered.path || '').split('/').at(-1)
		: null;
	const meta =
		purpose === 'delivered'
			? [detail.projectName, fileName].filter(Boolean).join(' · ')
			: `${detail.projectName} · ${format(t.pageOf, { total: preview.total ?? slides.length })}`;
	const statusId = `${uid}-status`;
	const blockedBy = { 'aria-describedby': statusId };

	const statusText = live.length
		? `${format(t.pendingCount, { count: live.length })} · ${t.resolveFirst}`
		: purpose === 'delivered'
			? format(t.pagesInDeck, { total: preview.total ?? slides.length })
			: format(t.pageOfBatch, {
					from: batch.from,
					to: batch.to,
					total: preview.total ?? slides.length,
				}) +
				(preview.more
					? ` · ${t.batchNote}`
					: purpose === 'final'
						? ` · ${t.approveFinalHint}`
						: '');

	const save = (
		<Button
			key="save"
			disabled={busy}
			onClick={() =>
				void sendAction({ action: 'save', draft: { page: currentIndex, requests } }, 'save')
			}
			busy={busyAction === 'save'}
			busyLabel={t.sendingSave}
			data-ppt-master-save
		>
			{t.saveLater}
		</Button>
	);
	// "提交修改要求" is a primary action whenever there is something to send;
	// then it is the only one, and the way forward (下一批 / 批准整稿) waits.
	const revise = (primary: boolean) =>
		requests.length ? (
			<Button
				key="revise"
				primary={primary}
				disabled={busy || !live.length}
				onClick={() =>
					void sendAction({ action: 'revise', requests: payloadRequests() }, 'revise')
				}
				busy={busyAction === 'revise'}
				busyLabel={t.sendingRevise}
				data-ppt-master-revise
			>
				{t.revise}
			</Button>
		) : null;
	const forward = (label: string, action: string, fields: CardAction, extraDisabled = false) => (
		<Button
			key={action}
			primary={!live.length}
			disabled={busy || Boolean(live.length) || extraDisabled}
			onClick={() => void sendAction(fields, action)}
			busy={busyAction === action}
			busyLabel={t.sendingSubmit}
			{...blockedBy}
			data-ppt-master-approve
		>
			{label}
		</Button>
	);

	let actions: (ReactNode | null)[];
	if (purpose === 'delivered') {
		actions = [
			<Button
				key="close"
				disabled={busy}
				onClick={() => void sendAction({ action: 'close' }, 'close')}
				data-ppt-master-close
			>
				{t.endView}
			</Button>,
			requests.length ? null : (
				<Button
					key="feedback"
					disabled={busy || !slides.length}
					onClick={addRequest}
					data-ppt-master-feedback
				>
					{t.feedback}
				</Button>
			),
			revise(true),
			<Button
				key="open"
				primary={!live.length}
				disabled={busy || !delivered?.openable}
				onClick={() => void open(delivered?.openable, 'deck')}
				busy={opening === 'deck'}
				busyLabel={t.downloading}
				data-ppt-master-open-deck
			>
				{t.openPptx}
			</Button>,
		];
	} else if (purpose === 'stage') {
		actions = [
			save,
			revise(Boolean(live.length)),
			forward(t.continueStage, 'skip', { action: 'skip' }),
		];
	} else {
		// The whole deck can be approved only once every requested page could be
		// shown: a page that failed is repaired first (the notice offers the way).
		actions = [
			save,
			revise(Boolean(live.length)),
			preview.more
				? forward(t.nextBatch, 'next', { action: 'next' })
				: forward(
						t.approveFinal,
						'approve',
						{ action: 'approve' },
						failed.length > 0 ||
							!slides.length ||
							preview.assets.some((asset) => asset.status !== 'Placed'),
					),
		];
	}
	if (preview.errorKind === 'save_failed' || preview.errorKind === 'save_conflict') {
		actions = [
			<Button
				key="leave"
				disabled={busy}
				onClick={() => void sendAction({ action: 'later' }, 'later')}
			>
				{t.leaveNoSave}
			</Button>,
			...actions,
		];
	}

	const restoredBanner =
		start.source && requests.length ? (
			<Notice tone="status">
				<p
					data-ppt-master-focus={
						firstFlagged < 0 && detail.focus === 'resume' ? '' : undefined
					}
					tabIndex={-1}
				>
					{format(t.restored, {
						count: requests.filter((request) => request.text.trim()).length,
					})}
				</p>
				{diff?.changed?.length ? (
					<p>
						{t.pageChanged}{' '}
						{joinList(
							lang,
							diff.changed.map((index) => format(t.page, { index })),
						)}
					</p>
				) : null}
				{diff?.removed?.length ? (
					<p>
						{t.pageRemoved}{' '}
						{joinList(
							lang,
							diff.removed.map((index) => format(t.page, { index })),
						)}
					</p>
				) : null}
				{firstFlagged >= 0 ? (
					<p>
						<Button
							small
							onClick={() => focusSoon(() => textRefs.current[firstFlagged])}
							data-ppt-master-focus={detail.focus === 'resume' ? '' : undefined}
						>
							{t.checkChanges}
						</Button>
					</p>
				) : null}
			</Notice>
		) : null;

	const errorNode = preview.error ? (
		<Notice tone="error" title={t.errorTitle} focusRef={errorRef}>
			<p data-ppt-master-focus tabIndex={-1}>
				{preview.error}
			</p>
			{preview.errorDetail ? (
				<p className="ppt-master-note-detail">{preview.errorDetail}</p>
			) : null}
		</Notice>
	) : failure ? (
		<Notice tone="error" title={t.errorTitle} focusRef={errorRef}>
			<p data-ppt-master-focus tabIndex={-1}>
				{failure}
			</p>
		</Notice>
	) : openError?.target === 'deck' ? (
		<Notice tone="error" title={t.failedToOpen} focusRef={errorRef}>
			<p data-ppt-master-focus tabIndex={-1}>
				{openError.reason}
			</p>
			<p className="ppt-master-mono">{format(t.fileAt, { path: delivered?.path || '' })}</p>
			<p>
				<Button
					small
					onClick={() => void open(delivered?.openable, 'deck')}
					data-ppt-master-retry
				>
					{t.retry}
				</Button>
			</p>
		</Notice>
	) : null;

	return (
		<CardShell
			detail={detail}
			view="preview"
			kicker={t[PURPOSE_LABEL[purpose]]}
			title={t[PURPOSE_TITLE[purpose]]}
			meta={meta}
			error={errorNode}
			bar={{ status: statusText, statusId, label: t[PURPOSE_LABEL[purpose]], actions }}
			headerExtra={
				countdown !== undefined ? (
					<>
						<span className="ppt-master-mono" data-ppt-master-countdown>
							{held
								? t.pausedHint
								: format(t.countdownHint, {
										seconds: Math.ceil(countdown.remainingMs / 1000),
									})}
						</span>
						<Button small disabled={busy} onClick={takeTime}>
							{t.takeTime}
						</Button>
					</>
				) : preview.budget_s ? (
					<span className="ppt-master-mono">
						{format(t.budgetHint, { seconds: preview.budget_s })}
					</span>
				) : null
			}
		>
			{restoredBanner}
			{preview.pagePlan
				?.filter((row) => row.application === 'adaptive')
				.map((row) => (
					<p key={row.page} className="ppt-master-hint">
						{t.planAdapt} · {row.page} · {row.title} — {row.reason}
					</p>
				))}
			{purpose === 'final' && preview.confirmedStyle ? (
				<details className="ppt-master-details">
					<summary className="ppt-master-summary">
						{t.styleSample} · {preview.confirmedStyle.label}
					</summary>
					<figure className="ppt-master-paper">
						{preview.confirmedStyle.cover ? (
							<img
								src={preview.confirmedStyle.cover}
								alt={preview.confirmedStyle.label}
							/>
						) : null}
						<figcaption>{preview.confirmedStyle.desc}</figcaption>
					</figure>
				</details>
			) : null}
			{preview.assets.length > 0 ? (
				<section aria-label={t.aiPictures}>
					<strong>{t.aiPictures}</strong>
					{preview.assets.map((asset) => (
						<p key={asset.id}>
							{format(t.page, { index: asset.page })} · {asset.purpose} ·{' '}
							{assetState(t, asset.status)}
						</p>
					))}
				</section>
			) : null}
			{slides.length ? null : <Notice tone="warn">{t.nothingToShow}</Notice>}

			{delivered && purpose === 'delivered' ? (
				<>
					<p className="ppt-master-file" data-ppt-master-file>
						{delivered.path}
					</p>
					{readFile && delivered.openable && (
						<DocumentPreview
							name={delivered.openable}
							load={(signal) => readFile(delivered.openable!, signal)}
						/>
					)}
					<Notice>{t.previewSource}</Notice>
				</>
			) : null}

			{failed.length ? (
				<Notice tone="warn">
					<p>{purpose === 'final' ? t.brokenPages : t.failedSlides}</p>
					<ul>
						{failed.map((page) => (
							<li key={page.file}>
								{page.index ? `${format(t.page, { index: page.index })} · ` : ''}
								{page.file} — {page.error}
								{purpose === 'final' ? (
									<>
										{' '}
										<Button
											small
											disabled={busy}
											onClick={() => fixPage(page)}
											data-ppt-master-fix={page.file}
										>
											{page.index
												? format(t.fixPage, { index: page.index })
												: t.feedback}
										</Button>
									</>
								) : null}
							</li>
						))}
					</ul>
				</Notice>
			) : null}

			{slides.length ? (
				<>
					<div
						className="ppt-master-stage"
						role="tabpanel"
						id={`${uid}-panel`}
						aria-labelledby={`${uid}-tab-${selected}`}
						data-ppt-master-stage-current={current.file}
					>
						{current.omitted ? <Notice tone="warn">{t.omittedNote}</Notice> : null}
						{url ? (
							<img src={url} alt={format(t.page, { index: currentIndex })} />
						) : (
							<p className="ppt-master-mono">{t.loading}</p>
						)}
						{current.openable ? (
							<div className="ppt-master-row">
								<Button
									small
									disabled={busy}
									onClick={() => void open(current.openable, 'page')}
									busy={opening === 'page'}
									busyLabel={t.downloading}
									data-ppt-master-open-page
								>
									{t.openSidebar}
								</Button>
								{openError?.target === 'page' ? (
									<>
										<span className="ppt-master-mono" role="alert">
											{t.failedToOpen} {openError.reason}
										</span>
										<Button
											small
											onClick={() => void open(current.openable, 'page')}
											data-ppt-master-retry
										>
											{t.retry}
										</Button>
									</>
								) : null}
							</div>
						) : null}
					</div>

					<div
						className="ppt-master-film"
						role="tablist"
						aria-label={t.thumbsLabel}
						onKeyDown={onTabKey}
						data-ppt-master-thumbs
					>
						{slides.map((slide, position) => {
							const index = pageNo(slide, position);
							return (
								<button
									type="button"
									key={slide.file}
									role="tab"
									id={`${uid}-tab-${position}`}
									ref={(node) => {
										tabRefs.current[position] = node;
									}}
									className="ppt-master-thumb"
									aria-selected={position === selected}
									aria-controls={`${uid}-panel`}
									tabIndex={position === selected ? 0 : -1}
									aria-label={format(t.page, { index })}
									data-ppt-master-slide={slide.file}
									onClick={() => setSelected(position)}
								>
									<SlideImage svg={slide.svg} />
									<span>{format(t.page, { index })}</span>
								</button>
							);
						})}
					</div>
				</>
			) : null}

			{warnings.length ? (
				<Notice tone="warn">
					<p>{t.warnings}</p>
					<ul>
						{warnings.map((warning, position) => (
							<li key={`${warning.position}-${position}`}>
								{format(t.page, {
									index: pageNo(slides[warning.position], warning.position),
								})}
								: {warning.text}
							</li>
						))}
					</ul>
				</Notice>
			) : null}

			{purpose === 'delivered' && !requests.length ? (
				<p className="ppt-master-hint">{t.feedbackHint}</p>
			) : null}

			<section
				className="ppt-master-requests"
				aria-label={t.requestsLabel}
				data-ppt-master-requests
			>
				{requests.map((request, index) => {
					const page = request.index == null ? null : request.index;
					const textLabel =
						page == null
							? t.requestTextWhole
							: format(t.requestTextFor, { index: page });
					const flag = isFlagged(request);
					return (
						<div
							className={`ppt-master-req${flag ? ' ppt-master-req-flag' : ''}`}
							key={index}
							role="group"
							aria-label={
								page == null
									? t.requestGroupWhole
									: format(t.requestGroupFor, { index: page })
							}
							data-ppt-master-request={index}
						>
							<label className="ppt-master-req-target">
								<span>{t.requestTarget}</span>
								<select
									value={page ?? ''}
									disabled={busy}
									onFocus={engage}
									onChange={(event) =>
										updateRequest(index, {
											index:
												event.target.value === ''
													? null
													: Number(event.target.value),
											file:
												event.target.value === ''
													? null
													: fileOf(Number(event.target.value)),
										})
									}
								>
									<option value="">{t.wholeDeck}</option>
									{slides.map((slide, position) => (
										<option key={slide.file} value={pageNo(slide, position)}>
											{format(t.page, { index: pageNo(slide, position) })}
										</option>
									))}
								</select>
							</label>
							<label className="ppt-master-req-text">
								<span>{textLabel}</span>
								<textarea
									className="ppt-master-ta"
									rows={2}
									placeholder={t.requestPlaceholder}
									value={request.text}
									disabled={busy}
									ref={(node) => {
										textRefs.current[index] = node;
									}}
									onFocus={engage}
									onChange={(event) =>
										updateRequest(index, { text: event.target.value })
									}
								/>
							</label>
							<Button
								small
								disabled={busy}
								onClick={() => removeRequest(index)}
								aria-label={t.removeRequest}
								data-ppt-master-remove
							>
								×
							</Button>
							{flag ? (
								<span className="ppt-master-badge ppt-master-badge-flag">
									{t.checkTag}
								</span>
							) : null}
						</div>
					);
				})}
				{purpose !== 'delivered' || requests.length ? (
					<div className="ppt-master-row">
						<Button
							small
							disabled={busy || !slides.length}
							onClick={addRequest}
							buttonRef={addRef}
							data-ppt-master-add
						>
							{currentIndex
								? format(t.addForPage, { index: currentIndex })
								: t.addRequest}
						</Button>
					</div>
				) : null}
			</section>
		</CardShell>
	);

	// The skill names pages by file; the 1-based index is the roster position.
	function fileOf(index: number) {
		return slides.find((slide, position) => pageNo(slide, position) === index)?.file ?? null;
	}
}

/** One thumbnail; each keeps its own Blob URL. */
function SlideImage({ svg }: { svg?: string | null }) {
	const url = useSvgUrl(svg);
	return url ? (
		<img src={url} alt="" loading="lazy" />
	) : (
		<span className="ppt-master-ph" style={{ aspectRatio: '16/10' }} />
	);
}
