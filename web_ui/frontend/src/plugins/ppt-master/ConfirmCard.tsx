/**
 * One confirmation card. Stage 1 answers “这份稿要达成什么目标？”, Stage 2
 * “用什么方式呈现？”. Each shows the few fields that answer its question
 * and folds the rest away without ever resetting it. One primary action sits
 * in the bar: confirm. “保存并稍后继续” is the way out, and the loop writes
 * the typed fields into the project before the call ends.
 *
 * Ported from the PPT Master DSH plugin's `src/ConfirmCard.jsx` (MIT).
 */

import {
	useCallback,
	useEffect,
	useLayoutEffect,
	useRef,
	useState,
	type KeyboardEvent,
	type ReactNode,
	type RefObject,
} from 'react';

import { useCardNotes } from '../notes';
import type { PluginCardProps } from '../types';
import { BasisGallery } from './BasisGallery';
import {
	confirmTitle,
	directionStyle,
	kindOfKey,
	useConfirmLoop,
	type ConfirmAction,
	type ConfirmDetail,
	type ConfirmReply,
} from './confirmLoop';
import { editedKeys, effectivePaletteSource, stageInitial } from './confirmModel';
import { ImageIntent, StyleStudio } from './DesignStudio';
import { clearDraft, draftKey, readDraft, writeDraft } from './draft';
import { focusSoon } from './focus';
import { Gallery, GalleryActions } from './Gallery';
import { format, hostLang, joinList, kindName, strings, type Strings } from './i18n';
import { TemplatePlan } from './TemplatePlan';
import type {
	CatalogItem,
	ConfirmFields,
	ConfirmModel,
	ExplicitTemplate,
	ProseField,
	Stage1Model,
	Stage2Model,
	StylePreview,
} from './types';
import { Button, CardShell, Choices, Notice, Section, TextField, Toggle } from './ui';

// Stage 1 answers one question; three fields carry it, the rest is on demand.
const STAGE1_CORE = ['audience', 'communication_intent', 'core_message'];
const PROSE_LABEL: Record<string, string> = {
	audience: 'fieldAudience',
	communication_intent: 'fieldIntent',
	audience_outcome: 'fieldOutcome',
	core_message: 'fieldCore',
	delivery_context: 'fieldContext',
	artifact_afterlife: 'fieldAfterlife',
	content_divergence: 'fieldDivergence',
};
const KEY_LABEL: Record<string, string> = {
	canvas: 'fieldCanvas',
	template: 'fieldTemplate',
	direction: 'fieldDirection',
	page_count: 'fieldPages',
	delivery_purpose: 'fieldPurpose',
	image_usage: 'fieldImages',
	image_notes: 'fieldImageNotes',
	image_ai_path: 'fieldAiPath',
	generation_mode: 'fieldMode',
	refine_spec: 'fieldRefine',
	design_spec_depth: 'fieldDepth',
	proactive_speaker_notes: 'fieldNotes',
	proactive_custom_animations: 'fieldAnimations',
	proactive_narration_audio: 'fieldNarration',
	template_application: 'fieldApplication',
	preferred_visual_style: 'deckStyle',
};
const TEMPLATE_WORDS = /template|workspace|模板|範本|テンプレート/i;

/** The card's bar: what is chosen so far on the left, the actions on the right. */
type Bar = { status?: ReactNode; statusId?: string; label?: string; actions: ReactNode };
type Update = (patch: Partial<ConfirmFields>) => void;

/** A field's name on the card: the page's own word for it, else the key. */
function keyLabel(t: Strings, key: string) {
	const [name, field] = key.split('.');
	const word = name === 'prose' ? PROSE_LABEL[field] : KEY_LABEL[name];
	const label = word ? t[word as keyof Strings] : '';
	return typeof label === 'string' && label ? label : name === 'prose' ? field : name;
}

/** What the card shows on its first mount: the loop's draft, else what this browser staged, else the recommendation. */
function startDraft(detail: ConfirmDetail, model: ConfirmModel): ConfirmFields {
	const echoed = detail.draft;
	const draft =
		echoed && Object.keys(echoed).length
			? echoed
			: (readDraft(draftKey(detail)) as ConfirmFields | null);
	if (!draft) return stageInitial(detail.stage, model);
	// Old drafts could combine several templates. Require a fresh pick before submitting.
	if (detail.stage === 1 && (draft.template?.selection_keys?.length ?? 0) > 1) {
		return { ...draft, template: { mode: 'templates', selection_keys: [], labels: {} } };
	}
	return draft;
}

/** The project the parked call names; its `input` is the validated tool arguments. */
function projectOf(input: unknown): string | undefined {
	try {
		const parsed = typeof input === 'string' ? (JSON.parse(input) as unknown) : input;
		const project = (parsed as { project?: unknown } | null)?.project;
		return typeof project === 'string' ? project : undefined;
	} catch {
		return undefined;
	}
}

/** The card of one parked `ppt_master_confirm` call: a shell while it loads, then one card per round. */
export function ConfirmCard({ host }: PluginCardProps) {
	const { detail, phase, send, openFailure, settled } = useConfirmLoop(
		host,
		projectOf(host.toolCall.input),
	);
	if (phase !== 'ready' || !detail) {
		const lang = detail?.lang ?? hostLang();
		const t = strings(lang);
		return (
			<CardShell
				detail={{ nonce: detail?.nonce ?? '', lang }}
				view="confirm"
				title={
					detail
						? confirmTitle(detail.stage, lang)
						: settled === undefined
							? t.opening
							: t.settled
				}
				error={
					openFailure || settled ? (
						<Notice tone="error" title={t.errorTitleConfirm}>
							<p>{openFailure || settled}</p>
						</Notice>
					) : null
				}
			/>
		);
	}
	return (
		<ConfirmCardView key={detail.nonce} detail={detail} send={send} callId={host.toolCall.id} />
	);
}

export function ConfirmCardView({
	detail,
	send: answer,
	callId,
}: {
	/** The round this card is drawn for: a new round is a new card. */
	detail: ConfirmDetail;
	/** The parked call this card answers: what the composer passes a note under. */
	callId: string;
	/** Answers this card's action with the next round, or with the tool's result. */
	send: (reply: ConfirmReply) => Promise<void>;
}) {
	const t = strings(detail.lang);
	const lang = detail.lang;
	const model: ConfirmModel = detail.model || ({} as ConfirmModel);
	const labels: Record<string, string> = model.labels || {};
	const key = draftKey(detail);
	const isStage1 = detail.stage === 1;
	const initial = stageInitial(detail.stage, model);
	const [draft, setDraft] = useState(() => startDraft(detail, model));
	const [busy, setBusy] = useState(false);
	const [busyAction, setBusyAction] = useState<string | null>(null);
	const [failure, setFailure] = useState<string | null>(null);
	const [invalid, setInvalid] = useState<string | null>(null);
	const sending = useRef(false);
	const templateRef = useRef<HTMLElement>(null);
	const errorRef = useRef<HTMLDivElement>(null);

	const brief = isStage1 ? (model as Stage1Model) : undefined;
	const plan = isStage1 ? undefined : (model as Stage2Model);
	const featured = brief?.template?.featured || [];
	const openQuick = Boolean(detail.focus?.startsWith('quick-open:'));
	const returnKey = openQuick
		? (detail.focus ?? '').slice('quick-open:'.length)
		: detail.focus?.startsWith('quick:')
			? detail.focus.slice('quick:'.length)
			: null;
	const chosenKey = draft.template?.selection_keys?.[0];
	const [basis, setBasis] = useState(returnKey ?? chosenKey ?? featured[0]?.key ?? '');
	const [projectsOpen, setProjectsOpen] = useState(
		returnKey !== null ||
			(draft.template?.mode === 'templates' &&
				(!chosenKey || featured.some((item) => item.key === chosenKey))),
	);
	const [preview, setPreview] = useState<CatalogItem | null>(null);
	const shell = useRef<HTMLDivElement>(null);
	const listPosition = useRef<{ top: number; trigger: HTMLElement | null; key: string } | null>(
		null,
	);
	const selectionKeys = draft.template?.selection_keys || [];
	const totalTemplates =
		Object.values(brief?.template?.counts || {}).reduce((a, b) => a + b, 0) +
		(brief?.template?.explicit?.length || 0);
	const focusInCard = (selector: string) =>
		focusSoon(() => shell.current?.querySelector<HTMLElement>(selector) ?? null);

	function toggleProjects() {
		if (projectsOpen) {
			setProjectsOpen(false);
			return;
		}
		if (selectionKeys.some((k) => !featured.some((item) => item.key === k))) {
			void navigate({ action: 'featured' });
			return;
		}
		setProjectsOpen(true);
		setBasis(selectionKeys[0] || featured[0]?.key || '');
		focusSoon(() => {
			const card = shell.current;
			if (!card) return null;
			const gallery = card.querySelector<HTMLElement>('.ppt-master-basis');
			const target = gallery?.querySelector<HTMLElement>('[data-center=true]');
			if (!target || !gallery) return card.querySelector<HTMLElement>('[data-project-mode]');
			// Bring the gallery controls and the choose action above the sticky footer.
			const top = card.getBoundingClientRect().top;
			const bottom =
				card.querySelector('.ppt-master-footer')?.getBoundingClientRect().top ??
				card.getBoundingClientRect().bottom;
			const bounds = gallery.getBoundingClientRect();
			const overflow = Math.min(bounds.bottom - bottom + 12, bounds.top - top - 12);
			if (overflow > 0) card.scrollTop += overflow;
			return target;
		});
	}
	function showPreview(item: CatalogItem) {
		listPosition.current = {
			top: shell.current?.scrollTop ?? 0,
			trigger: document.activeElement as HTMLElement | null,
			key: item.key,
		};
		setPreview(item);
	}
	function closePreview() {
		setPreview(null);
	}

	// A preview opens at its top; when it closes, the list is where it was and
	// focus returns to the cover or tile it left from.
	useLayoutEffect(() => {
		const card = shell.current;
		if (!card) return;
		if (preview) {
			card.scrollTop = 0;
			card.querySelector<HTMLElement>('.ppt-master-h h2')?.focus({ preventScroll: true });
		} else if (listPosition.current) {
			const { top, key: itemKey, trigger } = listPosition.current;
			card.scrollTop = top;
			const selector = detail.panel
				? `[data-ppt-master-template="${CSS.escape(itemKey)}"]`
				: trigger?.hasAttribute('data-featured-details')
					? '[data-featured-details]'
					: '[data-center=true]';
			card.querySelector<HTMLElement>(selector)?.focus({ preventScroll: true });
			listPosition.current = null;
		}
	}, [preview, detail.panel]);

	const edited = editedKeys(draft, initial);
	// What the user typed is staged for this browser, so a redrawn page never loses it.
	useEffect(() => {
		if (detail.panel) return;
		if (edited.length) writeDraft(key, { ...draft });
		else clearDraft(key);
	}, [key, draft, edited.length, detail.panel]);

	const update: Update = (patch) => setDraft((previous) => ({ ...previous, ...patch }));

	async function send(fields: ConfirmAction, action: string | null = null) {
		if (sending.current) return; // a second click during a send changes nothing
		sending.current = true;
		setBusy(true);
		setBusyAction(action);
		setFailure(null);
		setInvalid(null);
		try {
			await answer({ ...fields, draft } as ConfirmReply);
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
				await answer({ action: 'note', text });
				clearDraft(key);
			} catch (error) {
				setFailure(
					error instanceof Error && error.message ? error.message : t.failedToSend,
				);
				setBusy(false);
			}
		},
		[answer, key, t.failedToSend],
	);
	// While one of the card's own answers is on its way, the composer's text is not its to take.
	useCardNotes(callId, !busy, takeNote);

	function selectTemplate(item: CatalogItem | ExplicitTemplate) {
		if (selectionKeys.includes(item.key)) return;
		const kind = item.kind || kindOfKey(item.key);
		const label = item.label || ('id' in item ? item.id : '') || kind;
		setInvalid(null);
		update({
			template: {
				...draft.template,
				mode: 'templates',
				selection_keys: [item.key],
				labels: { [item.key]: label },
			},
		});
	}

	function clearTemplateKind(kind: string) {
		const keys = selectionKeys.filter((existing) => kindOfKey(existing) !== kind);
		update({
			template: {
				...draft.template,
				mode: keys.length ? 'templates' : 'free_design',
				selection_keys: keys,
			},
		});
	}

	function submitStage1() {
		const template = draft.template || { mode: 'free_design', selection_keys: [] };
		const chosen: Record<string, string> = {};
		const selection: Record<string, unknown> = {
			canvas: draft.canvas,
			prose: chosen,
			...(draft.preferred_visual_style
				? { preferred_visual_style: draft.preferred_visual_style }
				: {}),
			template: {
				mode: template.mode,
				selection_keys:
					template.mode === 'templates' ? [...(template.selection_keys || [])] : [],
			},
		};
		for (const field of brief?.prose || []) {
			if (field.locked) continue;
			const value = draft.prose?.[field.key] ?? '';
			if (value !== (field.value ?? '')) chosen[field.key] = value;
		}
		if (template.mode === 'templates' && !(template.selection_keys || []).length) {
			// The reason goes where the choice is, and focus follows it: the user
			// never has to scroll back up to learn why nothing happened.
			setInvalid(labels.template_selection_required);
			focusSoon(
				() =>
					templateRef.current?.querySelector<HTMLElement>('[data-ppt-master-focus]') ??
					null,
			);
			templateRef.current?.scrollIntoView({ block: 'center' });
			return;
		}
		void send({ action: 'submit', selection }, 'submit');
	}

	function submitStage2() {
		if (!plan) return;
		if (needsPlan) {
			void send({ action: 'replan' }, 'submit');
			return;
		}
		const lockedDepth = draft.generation_mode === 'split' || draft.refine_spec;
		const selection: Record<string, unknown> = {
			direction: draft.direction,
			page_count: draft.page_count ?? '',
			image_usage: [...(draft.image_usage || [])],
			image_notes: draft.image_notes ?? '',
			proactive_speaker_notes: Boolean(draft.proactive_speaker_notes),
			proactive_custom_animations: Boolean(draft.proactive_custom_animations),
			proactive_narration_audio: Boolean(draft.proactive_narration_audio),
			generation_mode: draft.generation_mode,
			refine_spec: Boolean(draft.refine_spec),
			design_spec_depth: lockedDepth ? 'complete' : (draft.design_spec_depth ?? 'brief'),
		};
		if (plan.design_version >= 2) {
			if (plan.presentation_mode === 'deck_locked') {
				const candidate = plan.directions.candidates[draft.direction ?? 0];
				selection.direction_id = candidate.id;
				selection.plan_digest = candidate.plan_digest;
			} else {
				const paletteSource = effectivePaletteSource(plan, draft);
				if (paletteSource) selection.palette_source = paletteSource;
				selection.visual_style_override = draft.visual_style_override || '';
			}
			selection.image_notes_origin = draft.image_notes_origin || 'recommended';
			if ((selection.image_usage as string[]).includes('ai')) {
				selection.rendering_override = draft.rendering_override || '';
				selection.ai_requirement = draft.ai_requirement || 'allowed';
				if (selection.ai_requirement === 'required')
					selection.required_assets = draft.required_assets;
			}
		}
		if (plan.delivery_purpose?.visible) selection.delivery_purpose = draft.delivery_purpose;
		if ((selection.image_usage as string[]).includes('ai'))
			selection.image_ai_path = draft.image_ai_path;
		if (plan.presentation_mode !== 'deck_locked' && plan.template_application?.visible)
			selection.template_application = draft.template_application ?? '';
		void send({ action: 'submit', selection }, 'submit');
	}

	// ---- what the card says -----------------------------------------------------
	const kicker = isStage1 ? labels.stage_anchors : labels.stage_final_plan;
	const locked = plan?.presentation_mode === 'deck_locked';
	const conflict =
		brief?.template_plan_v1 &&
		chosenKey &&
		kindOfKey(chosenKey) === 'deck' &&
		draft.preferred_visual_style;
	const needsPlan = locked && draft.page_count !== plan?.page_count.value;
	const title = isStage1 ? t.stage1Question : locked ? t.planTitle : t.stage2Question;
	const split = !isStage1 && draft.generation_mode === 'split';
	const submitLabel = needsPlan
		? t.planRebuild
		: isStage1
			? t.confirmStage1
			: split
				? t.confirmStage2Split
				: t.confirmStage2;
	const blocked =
		Boolean(conflict) ||
		(needsPlan && !/^[1-9]\d*$/.test(draft.page_count ?? '')) ||
		busy ||
		detail.projectionOk === false ||
		Boolean(draft.review_image_notes);
	// A refusal about the template belongs on the template block; any other
	// refusal is shown next to the action that caused it.
	const serverError = detail.error || null;
	const templateError =
		serverError && detail.errorKind === 'rejected' && TEMPLATE_WORDS.test(serverError)
			? serverError
			: null;
	const nearAction = serverError && !templateError ? serverError : null;
	const restored = detail.restored;

	const navigate = (fields: ConfirmAction) => send(fields, 'navigate');
	const fieldNames = (keys: string[] | undefined) =>
		joinList(
			lang,
			(keys || []).map((name) => keyLabel(t, name)),
		);
	const saveLater = (
		<Button
			key="save"
			disabled={busy}
			onClick={() => {
				void send({ action: 'save' }, 'save');
			}}
			busy={busyAction === 'save'}
			busyLabel={t.sendingSave}
			data-ppt-master-save
		>
			{t.saveLater}
		</Button>
	);
	const primary = (
		<Button
			key="submit"
			primary
			onClick={isStage1 ? submitStage1 : submitStage2}
			disabled={blocked}
			busy={busyAction === 'submit'}
			busyLabel={t.sendingSubmit}
			data-ppt-master-submit
		>
			{submitLabel}
		</Button>
	);
	const leave =
		detail.errorKind === 'save_failed' || detail.errorKind === 'save_conflict' ? (
			<Button
				key="leave"
				disabled={busy}
				onClick={() => {
					void send({ action: 'later' }, 'later');
				}}
				data-ppt-master-leave
			>
				{t.leaveNoSave}
			</Button>
		) : null;

	const briefStyle = brief?.visual_styles?.find(
		(item) => item.id === draft.preferred_visual_style,
	);
	const direction = draft.direction ?? 0;
	const directionName = plan?.directions?.candidates[direction]?.name;
	const styleName =
		!locked && plan && plan.design_version >= 2
			? directionStyle(plan, direction, draft.visual_style_override)?.label
			: undefined;
	// The gallery's bar names what is picked, as the form's own status line does.
	const picked = selectionKeys
		.map((k) => draft.template?.labels?.[k] || k.split(':').at(-1))
		.filter(Boolean);
	const formBar: Bar = detail.panel
		? {
				label: labels.sec_template_choice,
				status: picked.length
					? format(t.selectedName, { name: picked.join(' · ') })
					: t.noSelection,
				actions: (
					<GalleryActions
						t={t}
						busy={busy}
						picked={picked.length}
						onNavigate={navigate}
					/>
				),
			}
		: {
				status:
					plan && plan.design_version >= 2
						? [
								plan?.template_context?.label,
								directionName,
								locked &&
									(needsPlan
										? t.planStale
										: t.planAdapt +
											' × ' +
											(plan?.directions.candidates[
												direction
											]?.page_plan?.filter(
												(p) => p.application === 'adaptive',
											).length ?? 0)),
								styleName && !directionName?.endsWith(styleName) && styleName,
								draft.page_count && format(t.pageOf, { total: draft.page_count }),
								(draft.image_usage || []).includes('ai') &&
								draft.ai_requirement === 'required'
									? `${t.requiredAi} × ${(draft.required_assets || []).length}`
									: '',
							]
								.filter(Boolean)
								.join(' · ')
						: [
								briefStyle?.label,
								...picked,
								edited.length
									? format(t.editedCount, { count: edited.length })
									: t.recommendKept,
							]
								.filter(Boolean)
								.join(' · '),
				statusId: 'pptmaster-confirm-status',
				label: t.settingsLabel,
				actions: [leave, saveLater, primary],
			};

	const browse = (kind: string) =>
		navigate({ action: 'catalog', kind, offset: 0, query: '', origin: `quick:${basis}` });
	const allTemplates = (
		<Button
			className="ppt-master-link"
			disabled={busy}
			onClick={() => {
				void browse('all');
			}}
			data-ppt-master-focus={
				detail.focus === 'template:all' || detail.focus?.startsWith('quick:')
					? ''
					: undefined
			}
		>
			{t.allTemplates} ({totalTemplates})
		</Button>
	);
	let bar = preview ? null : formBar;
	if (busyAction === 'navigate' && bar) bar = { ...bar, status: t.opening };

	function escape(event: KeyboardEvent<HTMLDivElement>) {
		if (
			event.key !== 'Escape' ||
			event.nativeEvent.isComposing ||
			busy ||
			(!preview && !detail.panel)
		)
			return;
		event.preventDefault();
		event.stopPropagation();
		if (preview) closePreview();
		else if (detail.panel) void navigate({ action: 'back', restore: true });
	}

	const errorNode =
		nearAction || failure ? (
			<Notice
				tone="error"
				title={t.errorTitleConfirm}
				focusRef={errorRef}
				data-ppt-master-error
			>
				<p data-ppt-master-focus tabIndex={-1}>
					{nearAction || failure}
				</p>
			</Notice>
		) : null;

	const restoredBanner = restored ? (
		<Notice tone="status" data-ppt-master-restored>
			<p data-ppt-master-focus={detail.focus === 'resume' ? '' : undefined} tabIndex={-1}>
				{t.restoredDraft} {fieldNames(restored.edited)}
			</p>
			{restored.changedRecommendation && restored.changed?.length ? (
				<p>
					{restored.conflicts?.length ? t.conflictsHint : t.recommendationChanged}{' '}
					{fieldNames(restored.conflicts?.length ? restored.conflicts : restored.changed)}
					{restored.conflicts?.length ? '' : `。${t.unchangedHint}`}
				</p>
			) : null}
		</Notice>
	) : null;

	return (
		<CardShell
			detail={detail}
			view="confirm"
			cardRef={shell}
			onKeyDown={escape}
			kicker={preview || detail.panel ? null : kicker}
			title={preview ? t.previewTemplate : detail.panel ? t.basisTitle : title}
			meta={preview || detail.panel ? null : detail.projectName}
			headerExtra={
				preview ? (
					<Button onClick={closePreview}>{detail.panel ? t.backResults : t.back}</Button>
				) : null
			}
			error={errorNode}
			bar={bar}
		>
			{!preview && !detail.panel && restoredBanner}
			{detail.projectionOk === false ? (
				<Notice tone="warn">
					<p>{t.projectionBroken}</p>
					<p className="ppt-master-mono">{detail.projectionError}</p>
				</Notice>
			) : null}

			{detail.panel || preview ? (
				<Gallery
					detail={detail}
					t={t}
					draft={draft}
					busy={busy}
					onSelect={selectTemplate}
					onNavigate={navigate}
					preview={preview}
					showPreview={showPreview}
					closePreview={closePreview}
				/>
			) : isStage1 ? (
				<Stage1
					model={model as Stage1Model}
					labels={labels}
					t={t}
					draft={draft}
					busy={busy}
					update={update}
					invalid={invalid || templateError}
					templateRef={templateRef}
					briefStyle={briefStyle}
					onSelectTemplate={selectTemplate}
					onClearKind={clearTemplateKind}
					useFree={() => {
						update({
							template: {
								...draft.template,
								mode: 'free_design',
								selection_keys: [],
								labels: {},
							},
						});
						setInvalid(null);
						setProjectsOpen(false);
						focusInCard('[data-project-mode]');
					}}
				>
					<p className="ppt-master-mode-help">
						{draft.template?.mode === 'templates' ? t.workspaceHelp : t.nextDirections}
					</p>
					<div className="ppt-master-row-between">
						<Button
							data-project-mode
							aria-expanded={projectsOpen}
							disabled={busy}
							onClick={toggleProjects}
							data-ppt-master-focus={
								detail.focus?.startsWith('template:') ? '' : undefined
							}
						>
							{projectsOpen ? t.hideProjects : t.browseProjects}
						</Button>
						{projectsOpen && allTemplates}
					</div>
					{projectsOpen && (
						<BasisGallery
							t={t}
							focusActive={openQuick}
							items={featured}
							activeKey={basis}
							setActive={setBasis}
							template={draft.template}
							busy={busy}
							onSelect={selectTemplate}
							onDetails={showPreview}
						/>
					)}
				</Stage1>
			) : (
				<Stage2
					reselect={() => void send({ action: 'reselect_template' }, 'navigate')}
					model={model as Stage2Model}
					labels={labels}
					t={t}
					draft={draft}
					busy={busy}
					update={update}
				/>
			)}
		</CardShell>
	);
}

function Stage1({
	model,
	labels,
	t,
	draft,
	busy,
	update,
	invalid,
	templateRef,
	briefStyle,
	onSelectTemplate,
	onClearKind,
	useFree,
	children,
}: {
	model: Stage1Model;
	labels: Record<string, string>;
	t: Strings;
	draft: ConfirmFields;
	busy: boolean;
	update: Update;
	invalid: string | null;
	templateRef: RefObject<HTMLElement | null>;
	briefStyle: StylePreview | undefined;
	onSelectTemplate: (item: ExplicitTemplate) => void;
	onClearKind: (kind: string) => void;
	useFree: () => void;
	children: ReactNode;
}) {
	const template = draft.template || { mode: 'free_design', selection_keys: [], labels: {} };
	const explicit = model.template?.explicit || [];
	const selectedKeys = template.selection_keys || [];
	const usesTemplates = template.mode === 'templates';
	const templateErrorRef = useRef<HTMLDivElement>(null);
	const name = (kind: string) => kindName(t, kind);
	const core = (model.prose || []).filter((field) => STAGE1_CORE.includes(field.key));
	const extra = (model.prose || []).filter((field) => !STAGE1_CORE.includes(field.key));
	const freeLabel = model.template?.mode === 'templates' ? t.freeBasis : t.freeRecommendation;
	const basisLabel = selectedKeys.length
		? format(t.templateSelectedSummary, { count: selectedKeys.length })
		: t.chooseWorkspace;
	const summary = [usesTemplates ? basisLabel : freeLabel, briefStyle?.label]
		.filter(Boolean)
		.join(' · ');
	const proseField = (field: ProseField) => (
		<TextField
			key={field.key}
			inputId={`ppt-master-prose-${field.key}`}
			name={field.key}
			label={field.label}
			value={draft.prose?.[field.key] ?? ''}
			placeholder={field.placeholder}
			rows={3}
			locked={field.locked}
			disabled={busy}
			onChange={(value) => update({ prose: { ...draft.prose, [field.key]: value } })}
		/>
	);

	return (
		<>
			{core.filter((field) => field.key === 'core_message').map(proseField)}
			<section
				className="ppt-master-sec"
				ref={templateRef}
				data-ppt-master-template
				aria-labelledby="pptmaster-template-title"
			>
				<h3 className="ppt-master-sec-title" id="pptmaster-template-title">
					{t.designChoice}{' '}
					<span className="ppt-master-badge" data-ppt-master-template-summary>
						{summary}
					</span>
				</h3>
				{invalid ? (
					<Notice tone="error" focusRef={templateErrorRef} data-ppt-master-template-error>
						<p data-ppt-master-focus tabIndex={-1}>
							{invalid}
						</p>
					</Notice>
				) : null}
				{briefStyle &&
					model.template_plan_v1 &&
					selectedKeys.some((k) => kindOfKey(k) === 'deck') && (
						<Notice tone="warn">{t.planConflict}</Notice>
					)}
				{briefStyle && (
					<Button disabled={busy} onClick={() => update({ preferred_visual_style: '' })}>
						{model.template_plan_v1 && usesTemplates ? t.planKeep : t.followDirection}
					</Button>
				)}
				{usesTemplates && (
					<div className="ppt-master-row">
						<Button small disabled={busy} data-use-free onClick={useFree}>
							{t.useFree}
						</Button>
						{selectedKeys.length > 0 && (
							<small>{format(t.freeReplaces, { count: selectedKeys.length })}</small>
						)}
					</div>
				)}
				{selectedKeys.map((key) => (
					<div
						className="ppt-master-row-between ppt-master-picked"
						key={key}
						data-ppt-master-selected-kind={kindOfKey(key)}
					>
						<span>
							{name(kindOfKey(key))} ·{' '}
							<strong>{template.labels?.[key] || key.split(':').at(-1)}</strong>
						</span>
						<Button
							small
							disabled={busy}
							onClick={() => onClearKind(kindOfKey(key))}
							aria-label={`${t.removeAsset} · ${name(kindOfKey(key))}`}
						>
							{t.removeAsset}
						</Button>
					</div>
				))}
				{explicit.length > 0 && (
					<>
						<p className="ppt-master-hint">{labels.template_explicit_hint}</p>
						{explicit.map((item) => (
							<Toggle
								key={item.key}
								id={`ppt-master-explicit-${item.key.replace(/[^A-Za-z0-9_-]/g, '_')}`}
								label={`${item.label} · ${name(item.kind)} (${labels.template_source_explicit})`}
								desc={item.path}
								checked={selectedKeys.includes(item.key)}
								disabled={busy}
								onChange={(checked) =>
									checked ? onSelectTemplate(item) : onClearKind(item.kind)
								}
							/>
						))}
					</>
				)}
				{children}
			</section>

			<Section title={t.goalSection}>
				{core.filter((field) => field.key !== 'core_message').map(proseField)}
			</Section>

			<Section collapsible summary={t.moreSettings} hint={t.moreSettingsHint}>
				{extra.map(proseField)}
				<div className="ppt-master-field">
					<span className="ppt-master-field-label" id="pptmaster-canvas-label">
						{labels.sec_canvas}
					</span>
					<Choices
						label={labels.sec_canvas}
						options={model.canvas?.options || []}
						value={draft.canvas ?? ''}
						onChange={(canvas) => update({ canvas })}
						disabled={busy}
					/>
				</div>
			</Section>
		</>
	);
}

function Stage2({
	reselect,
	model,
	labels,
	t,
	draft,
	busy,
	update,
}: {
	model: Stage2Model;
	reselect: () => void;
	labels: Record<string, string>;
	t: Strings;
	draft: ConfirmFields;
	busy: boolean;
	update: Update;
}) {
	const lockedDepth = draft.generation_mode === 'split' || Boolean(draft.refine_spec);
	const usesAi = (draft.image_usage || []).includes('ai');

	// "none" is exclusive, as on the page.
	function setImageUsage(next: string[], extra: Partial<ConfirmFields> = {}) {
		const previous = draft.image_usage || [];
		const usage =
			extra.ai_requirement !== undefined
				? next
				: previous.includes('none')
					? next.filter((id) => id !== 'none')
					: next.includes('none')
						? ['none']
						: next;
		const patch: Partial<ConfirmFields> = { image_usage: usage, ...extra };
		if (
			draft.image_notes_origin === 'user' &&
			draft.image_notes?.trim() &&
			(!previous.every((id) => usage.includes(id)) ||
				!usage.every((id) => previous.includes(id)) ||
				(extra.ai_requirement !== undefined &&
					extra.ai_requirement !== draft.ai_requirement))
		) {
			patch.review_image_notes = true;
		}
		if (model.design_version >= 2 && draft.image_notes_origin !== 'user') {
			const original = model.image?.usage || [];
			patch.image_notes =
				original.length === usage.length && usage.every((id) => original.includes(id))
					? model.image.notes
					: '';
		}
		update(patch);
	}

	return (
		<>
			{model.presentation_mode === 'partial_template' && (
				<p>
					{model.template_context?.label} ·{' '}
					{model.template_context?.kind === 'layout'
						? t.planLayout
						: model.template_context?.kind === 'brand'
							? t.planBrand
							: model.template_context?.kind === 'style'
								? t.planMethod
								: t.planPartial}
				</p>
			)}
			{!model.template_plan_v1 && model.template_application?.visible && (
				<p className="ppt-master-hint">{t.planOld}</p>
			)}
			{model.presentation_mode === 'deck_locked' ? (
				<TemplatePlan {...{ model, draft, update, t, busy, reselect, labels }} />
			) : (
				<StyleStudio
					model={model}
					draft={draft}
					update={update}
					t={t}
					busy={busy}
					labels={labels}
				/>
			)}
			{model.design_version >= 2 && (
				<>
					<ImageIntent
						model={model}
						draft={draft}
						update={update}
						t={t}
						busy={busy}
						setUsage={setImageUsage}
					/>
					{draft.review_image_notes && (
						<Notice tone="warn">
							<TextField
								inputId="ppt-master-review-image-notes"
								label={labels.image_usage_notes}
								value={draft.image_notes}
								disabled={busy}
								onChange={(value) => update({ image_notes: value })}
							/>
							<Button
								small
								disabled={busy}
								onClick={() => update({ review_image_notes: false })}
							>
								{t.confirmImageNotes}
							</Button>
						</Notice>
					)}
				</>
			)}

			<Section>
				{model.delivery_purpose?.visible ? (
					<div className="ppt-master-field">
						<span className="ppt-master-field-label">{labels.delivery_purpose}</span>
						<Choices
							label={labels.delivery_purpose}
							options={model.delivery_purpose.options || []}
							value={draft.delivery_purpose ?? ''}
							onChange={(value) => update({ delivery_purpose: value })}
							disabled={busy}
							stacked
						/>
					</div>
				) : null}
				<TextField
					inputId="ppt-master-page-count"
					label={labels.sec_pages}
					value={draft.page_count ?? ''}
					placeholder={labels.placeholder_pages}
					disabled={busy}
					onChange={(value) => update({ page_count: value })}
				/>
			</Section>

			<Section collapsible summary={t.productionOptions} hint={t.productionOptionsHint}>
				<h3 className="ppt-master-sec-title">{labels.sec_images}</h3>
				<Choices
					multiple
					label={labels.sec_images}
					options={model.image?.options || []}
					value={draft.image_usage || []}
					onChange={setImageUsage}
					disabled={busy}
				/>
				{usesAi ? (
					<div className="ppt-master-field">
						<span className="ppt-master-field-label">{labels.image_ai_path}</span>
						<Choices
							label={labels.image_ai_path}
							options={model.image?.ai_path?.options || []}
							value={draft.image_ai_path ?? ''}
							onChange={(value) => update({ image_ai_path: value })}
							disabled={busy}
							stacked
						/>
					</div>
				) : null}
				<TextField
					inputId="ppt-master-image-notes"
					label={labels.image_usage_notes}
					value={draft.image_notes ?? ''}
					placeholder={labels.image_usage_notes_placeholder}
					rows={2}
					disabled={busy}
					onChange={(value) =>
						update({
							image_notes: value,
							...(model.design_version >= 2 ? { image_notes_origin: 'user' } : {}),
						})
					}
				/>

				<h3 className="ppt-master-sec-title">{labels.sec_mode}</h3>
				<div className="ppt-master-field">
					<Choices
						stacked
						label={labels.sec_mode}
						options={model.production?.generation_mode?.options || []}
						value={draft.generation_mode ?? ''}
						onChange={(value) => update({ generation_mode: value })}
						disabled={busy}
					/>
					{draft.generation_mode === 'split' ? (
						<p className="ppt-master-hint" data-ppt-master-split-note>
							{t.splitNote}
						</p>
					) : null}
				</div>
				<div className="ppt-master-field">
					<span className="ppt-master-field-label">{labels.sec_refine}</span>
					<Toggle
						id="ppt-master-refine"
						label={draft.refine_spec ? labels.refine_on_desc : labels.refine_off_desc}
						checked={Boolean(draft.refine_spec)}
						disabled={busy}
						onChange={(value) => update({ refine_spec: value })}
					/>
				</div>
				<div className="ppt-master-field">
					<span className="ppt-master-field-label">{labels.sec_design_spec_depth}</span>
					<div>
						<Choices
							stacked
							label={labels.sec_design_spec_depth}
							options={model.production?.design_spec_depth?.options || []}
							value={lockedDepth ? 'complete' : (draft.design_spec_depth ?? '')}
							onChange={(value) => update({ design_spec_depth: value })}
							disabled={busy || lockedDepth}
						/>
						{lockedDepth ? (
							<p className="ppt-master-hint">{labels.design_spec_depth_locked}</p>
						) : null}
					</div>
				</div>

				<h3 className="ppt-master-sec-title">{labels.sec_proactive_execution}</h3>
				<p className="ppt-master-hint">{labels.proactive_execution_hint}</p>
				<Toggle
					id="ppt-master-notes"
					label={labels.proactive_speaker_notes}
					desc={labels.proactive_speaker_notes_desc}
					checked={Boolean(draft.proactive_speaker_notes)}
					disabled={busy}
					onChange={(value) => update({ proactive_speaker_notes: value })}
				/>
				<Toggle
					id="ppt-master-animations"
					label={labels.proactive_custom_animations}
					desc={labels.proactive_custom_animations_desc}
					checked={Boolean(draft.proactive_custom_animations)}
					disabled={busy}
					onChange={(value) => update({ proactive_custom_animations: value })}
				/>
				<Toggle
					id="ppt-master-narration"
					label={labels.proactive_narration_audio}
					desc={labels.proactive_narration_audio_desc}
					checked={Boolean(draft.proactive_narration_audio)}
					disabled={busy}
					onChange={(value) => update({ proactive_narration_audio: value })}
				/>

				{model.presentation_mode !== 'deck_locked' &&
				model.template_application?.visible ? (
					<>
						<h3 className="ppt-master-sec-title">{labels.sec_template_application}</h3>
						<p className="ppt-master-hint">{labels.template_application_hint}</p>
						<TextField
							inputId="ppt-master-template-application"
							label={labels.sec_template_application}
							value={draft.template_application ?? ''}
							placeholder={labels.placeholder_template_application}
							rows={3}
							disabled={busy}
							onChange={(value) => update({ template_application: value })}
						/>
					</>
				) : null}
			</Section>
		</>
	);
}
