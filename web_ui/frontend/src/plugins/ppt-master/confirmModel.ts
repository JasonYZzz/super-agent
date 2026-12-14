/**
 * The initial card draft of a confirmation stage, and the three-way merge a
 * saved draft goes through when its recommendation has changed since.
 *
 * Pure data with no host imports: the confirmation loop and the card build
 * the same initial draft, so what is saved as a baseline is exactly what the
 * card showed.
 */

import type { ConfirmFields, ConfirmModel, Stage, Stage1Model, Stage2Model } from './types';

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

export function stage1Initial(model: Stage1Model): ConfirmFields {
	const template = model.template || { mode: 'free_design', selection_keys: [], featured: [] };
	const preselected = [...(template.preselected_keys || [])];
	return {
		...(model.visual_styles
			? { preferred_visual_style: model.preferred_visual_style || '' }
			: {}),
		prose: Object.fromEntries(
			(model.prose || []).map((field) => [field.key, field.value ?? '']),
		),
		canvas: model.canvas?.value ?? '',
		template: {
			mode: template.mode ?? 'free_design',
			selection_keys: preselected,
			labels: Object.fromEntries(
				preselected.map((key) => [
					key,
					template.preselected_labels?.[key] ||
						template.featured?.find((item) => item.key === key)?.label ||
						(template.explicit?.find((item) => item.key === key)?.label ??
							key.split(':').at(-1)) ||
						key,
				]),
			),
		},
	};
}

export function stage2Initial(model: Stage2Model): ConfirmFields {
	const production = model.production || {};
	const locked = model.presentation_mode === 'deck_locked';
	const preferred = locked ? '' : model.preferred_visual_style || '';
	return {
		...(model.design_version >= 3 ? { palette_source: preferred ? 'sample' : '' } : {}),
		...(model.design_version >= 2
			? {
					review_image_notes: false,
					visual_style_override: preferred,
					rendering_override: '',
					ai_requirement: 'allowed',
					required_assets: [],
					image_notes_origin: 'recommended',
				}
			: {}),
		direction: model.directions?.selected ?? 0,
		...(locked
			? {
					direction_id: model.directions.candidates[model.directions.selected].id,
					selection_sha256: model.template_context?.selection_sha256,
				}
			: {}),
		delivery_purpose: model.delivery_purpose?.value ?? 'balanced',
		page_count: model.page_count?.value ?? '',
		image_usage: [...(model.image?.usage || [])],
		image_notes: model.image?.notes ?? '',
		image_ai_path: model.image?.ai_path?.value ?? '',
		proactive_speaker_notes: production.proactive_speaker_notes ?? true,
		proactive_custom_animations: production.proactive_custom_animations ?? false,
		proactive_narration_audio: production.proactive_narration_audio ?? false,
		generation_mode: production.generation_mode?.value ?? 'continuous',
		refine_spec: production.refine_spec ?? false,
		design_spec_depth: production.design_spec_depth?.value ?? 'brief',
		...(locked ? {} : { template_application: model.template_application?.value ?? '' }),
	};
}

export function effectivePaletteSource(model: Stage2Model, draft: ConfirmFields) {
	if (!draft.visual_style_override || !draft.palette_source) return '';
	return model.directions.candidates[draft.direction ?? 0]?.keep_palette
		? 'direction'
		: draft.palette_source;
}

export function stageInitial(stage: Stage, model: ConfirmModel): ConfirmFields {
	return stage === 1 ? stage1Initial(model as Stage1Model) : stage2Initial(model as Stage2Model);
}

/** Draft keys whose value differs from the baseline. Prose is compared one field at a time. */
export function editedKeys(fields: ConfirmFields | undefined, baseline: ConfirmFields | undefined) {
	const out: string[] = [];
	for (const [key, value] of Object.entries(fields || {})) {
		if (key === 'prose') {
			for (const [name, text] of Object.entries(fields?.prose || {})) {
				if (!same(text, baseline?.prose?.[name])) out.push(`prose.${name}`);
			}
			continue;
		}
		if (!same(value, baseline?.[key as keyof ConfirmFields])) out.push(key);
	}
	return out;
}

export interface MergedDraft {
	fields: ConfirmFields;
	edited: string[];
	changed: string[];
	conflicts: string[];
}

/**
 * Merge a saved draft onto a fresh initial draft.
 *
 * Only what the user edited is carried over; a field nobody touched keeps
 * the new recommendation. `changed` names the fields whose recommendation
 * moved since the draft was saved and `conflicts` those the user also edited,
 * which the card asks the user to check before submitting.
 */
export function mergeDraft(
	saved:
		| { fields?: Record<string, unknown>; baseline?: Record<string, unknown> }
		| null
		| undefined,
	initial: ConfirmFields,
	model?: ConfirmModel,
): MergedDraft {
	const fields = saved?.fields;
	if (!fields || typeof fields !== 'object')
		return { fields: initial, edited: [], changed: [], conflicts: [] };
	const typed = fields as ConfirmFields;
	const baseline = (
		saved?.baseline && typeof saved.baseline === 'object' ? saved.baseline : {}
	) as ConfirmFields;
	const edited = editedKeys(typed, baseline);
	const changed = editedKeys(initial, baseline);
	const conflicts = edited.filter((key) => changed.includes(key));
	const merged: ConfirmFields = { ...initial, prose: { ...(initial.prose || {}) } };
	for (const key of edited) {
		if (key.startsWith('prose.')) {
			const name = key.slice('prose.'.length);
			if (name in (initial.prose || {}))
				merged.prose = { ...merged.prose, [name]: typed.prose?.[name] ?? '' };
		} else if (key in initial) {
			(merged as Record<string, unknown>)[key] = (typed as Record<string, unknown>)[key];
		}
	}
	if (!initial.prose) delete merged.prose;
	if (model && 'directions' in model && model.presentation_mode === 'deck_locked') {
		const sameTemplate = typed.selection_sha256 === initial.selection_sha256;
		const index = sameTemplate
			? model.directions.candidates.findIndex((item) => item.id === typed.direction_id)
			: -1;
		merged.direction = index < 0 ? initial.direction : index;
		merged.direction_id = model.directions.candidates[merged.direction ?? 0]?.id;
		merged.selection_sha256 = initial.selection_sha256;
		if (index < 0) conflicts.push('direction');
		for (const key of ['visual_style_override', 'palette_source'] as const) {
			if (typed[key]) conflicts.push(key);
			merged[key] = '';
		}
	}
	if (
		'image_notes_origin' in initial &&
		!('image_notes_origin' in fields) &&
		edited.includes('image_notes')
	) {
		merged.image_notes_origin = 'user';
	}
	return { fields: merged, edited, changed, conflicts };
}

/**
 * What the card shows as edited but its submit left out or changed.
 *
 * Every prose field the user changed on the card must reach the selection
 * with the same words, and a template mode of `templates` must carry the
 * keys the draft shows. Anything else dropped the user's typing, and the
 * submit is refused for a retry.
 */
export function droppedEdits(
	selection: Record<string, unknown> | undefined,
	draft: ConfirmFields | undefined,
	model: ConfirmModel,
	stage: Stage,
) {
	const chosen = selection && typeof selection === 'object' ? selection : {};
	const fields = draft && typeof draft === 'object' ? draft : {};
	const lost: string[] = [];
	if (stage === 1 && 'prose' in model) {
		const prose =
			chosen.prose && typeof chosen.prose === 'object'
				? (chosen.prose as Record<string, string>)
				: {};
		for (const field of model.prose || []) {
			if (field.locked) continue;
			const shown = fields.prose?.[field.key];
			const recommended = field.value ?? '';
			if (shown === undefined || shown === recommended) continue; // untouched on the card
			if ((prose[field.key] ?? recommended) !== shown) lost.push(`prose.${field.key}`);
		}
		if ((fields.preferred_visual_style || '') !== (chosen.preferred_visual_style || ''))
			lost.push('preferred_visual_style');
		const template = fields.template;
		if (template?.mode === 'templates') {
			const wanted = [...(template.selection_keys || [])].sort();
			const sent = [
				...(((chosen.template as ConfirmFields['template'])?.selection_keys ||
					[]) as string[]),
			].sort();
			if (
				(chosen.template as ConfirmFields['template'])?.mode !== 'templates' ||
				JSON.stringify(wanted) !== JSON.stringify(sent)
			) {
				lost.push('template');
			}
		}
	}
	if (stage === 2 && 'directions' in model && model.design_version >= 2) {
		const keys = ['image_usage', 'image_notes', 'image_notes_origin', 'visual_style_override'];
		if ('presentation_mode' in model && model.presentation_mode === 'deck_locked') {
			keys.splice(keys.indexOf('visual_style_override'), 1);
			keys.push('direction', 'direction_id', 'page_count');
			if (model.delivery_purpose.visible) keys.push('delivery_purpose');
			if (chosen.visual_style_override || chosen.palette_source)
				lost.push('visual_style_override');
		}
		const chosenSource = (chosen.palette_source as string | undefined) || fields.palette_source;
		if (
			model.design_version >= 3 &&
			chosenSource &&
			effectivePaletteSource(model as Stage2Model, fields) !== chosen.palette_source
		)
			lost.push('palette_source');
		if (fields.image_usage?.includes('ai')) {
			keys.push('ai_requirement', 'rendering_override');
			if (fields.ai_requirement === 'required') keys.push('required_assets');
		}
		for (const key of keys) {
			if (key in fields && !same(fields[key as keyof ConfirmFields], chosen[key]))
				lost.push(key);
		}
		if (fields.review_image_notes) lost.push('image_notes');
	}
	return lost;
}
