/**
 * Shapes the ppt-master skill serves through its surface commands
 * (`scripts/surface/cli.py`), as far as the cards read them. The skill owns
 * these shapes; nothing here is sent back to it except what a command takes.
 */

export type Stage = 1 | 2;

/** What every card view knows about the round it was drawn for. */
export interface CardDetail {
	nonce: string;
	lang: string;
	stage?: number;
	/** Where focus lands when the card opens: a control, "error" or "resume". */
	focus?: string | null;
}

export interface Choice {
	id: string;
	label: string;
	desc?: string;
	dim?: string;
}

export interface ProseField {
	key: string;
	label: string;
	placeholder: string;
	value: string;
	locked: boolean;
}

export interface StylePreview {
	id: string;
	label: string;
	desc: string;
	cover: string | null;
	palette?: Record<string, string>;
	rendering?: string;
}

/** A template candidate: `library:<kind>:<id>`, `library:local:<kind>:<id>` or `explicit:<digest>:<kind>`. */
export interface CatalogItem {
	key: string;
	kind: string;
	id?: string;
	label: string;
	summary?: string;
	pages?: string[];
	poster?: string | null;
	cover?: string | null;
}

export interface ExplicitTemplate {
	key: string;
	kind: string;
	label: string;
	path: string;
}

export interface PagePlan {
	page: number;
	title: string;
	application: 'adaptive' | 'reuse';
	reason?: string;
	source_prototype: string;
}
interface PlanProtocol {
	design_version?: number;
	template_plan_v1?: boolean;
}
export interface Stage1Model extends PlanProtocol {
	preferred_visual_style?: string;
	prose: ProseField[];
	canvas: { value: string; options: Choice[] };
	template: {
		mode: string;
		counts: Record<string, number>;
		explicit: ExplicitTemplate[];
		featured: CatalogItem[];
		preselected_keys: string[];
		preselected_labels?: Record<string, string>;
	};
	visual_styles?: StylePreview[];
	labels: Record<string, string>;
}

export interface Direction {
	page_plan?: PagePlan[];
	plan_digest?: string;
	mode_behavior?: string;
	index: number;
	id: string;
	name: string;
	note: string;
	recommended: boolean;
	palette: Record<string, string>;
	base_visual_style: string;
	visual_style_behavior: string;
	image_strategy: { name: string; rendering: string };
	keep_palette: boolean;
	keep_rendering: boolean;
	locked_rendering: boolean;
}

export interface Stage2Model extends PlanProtocol {
	presentation_mode?: 'deck_locked' | 'partial_template' | 'free_design';
	template_context?:
		| (CatalogItem & { selection_sha256: string; prototypes: string[]; locks: string[] })
		| null;
	design_version: number;
	preferred_visual_style: string;
	visual_styles: StylePreview[];
	renderings: { id: string; label: string; cover: string | null }[];
	directions: { selected: number; candidates: Direction[] };
	delivery_purpose: { visible: boolean; value: string; options: Choice[] };
	page_count: { value: string };
	image: {
		usage: string[];
		options: Choice[];
		notes: string;
		ai_path: { value: string; options: Choice[] };
	};
	production: {
		proactive_speaker_notes: boolean;
		proactive_custom_animations: boolean;
		proactive_narration_audio: boolean;
		generation_mode: { value: string; options: Choice[] };
		refine_spec: boolean;
		design_spec_depth: { value: string; options: Choice[] };
	};
	template_application: { visible: boolean; value: string };
	labels: Record<string, string>;
}

export type ConfirmModel = Stage1Model | Stage2Model;

export interface RequiredAsset {
	id: string;
	page: number;
	purpose: string;
}

/** What the user has filled in on a confirmation card: the recommendation's defaults plus edits. */
export interface ConfirmFields {
	prose?: Record<string, string>;
	canvas?: string;
	template?: { mode: string; selection_keys: string[]; labels?: Record<string, string> };
	preferred_visual_style?: string;
	palette_source?: string;
	review_image_notes?: boolean;
	visual_style_override?: string;
	rendering_override?: string;
	ai_requirement?: string;
	required_assets?: RequiredAsset[];
	image_notes_origin?: string;
	direction?: number;
	direction_id?: string;
	selection_sha256?: string;
	delivery_purpose?: string;
	page_count?: string;
	image_usage?: string[];
	image_notes?: string;
	image_ai_path?: string;
	proactive_speaker_notes?: boolean;
	proactive_custom_animations?: boolean;
	proactive_narration_audio?: boolean;
	generation_mode?: string;
	refine_spec?: boolean;
	design_spec_depth?: string;
	template_application?: string;
}

/** One stored host draft, as `draft.read` and `confirm.view` return it. */
export interface DraftDocument {
	kind: 'confirm' | 'review';
	key?: string;
	version: number;
	saved_at?: string;
	session?: string | null;
	draft: Record<string, unknown>;
}

export interface ConfirmView {
	stage: Stage;
	lang: string;
	project: string;
	project_name: string;
	revision: string;
	projection_ok: boolean;
	projection_error: string | null;
	model: ConfirmModel;
	/** The saved host draft for this stage, or null. */
	draft: DraftDocument | null;
}

export interface CatalogPage {
	kind: string;
	query: string;
	offset: number;
	limit: number;
	total: number;
	items: CatalogItem[];
}

/** One page of `svg_output/`, before it is rendered. */
export interface SlideListing {
	index?: number;
	file: string;
	mtime?: number | null;
	ok?: boolean;
	error?: string;
}

export interface SlideWarning {
	icon?: string;
	image?: string;
	reason: string;
}

export interface RenderedSlide extends SlideListing {
	svg?: string | null;
	bytes?: number;
	warnings?: SlideWarning[];
	/** Workspace-relative path of the published preview, when it has one. */
	openable?: string | null;
	/** Set by the host loop when the page stayed over the card's byte budget. */
	omitted?: boolean;
}

export interface Asset {
	id: string;
	page: number;
	purpose: string;
	status: string;
}

export interface PreviewListing {
	page_plan?: PagePlan[];
	slides: SlideListing[];
	revision?: string | null;
	review_id?: string;
	approved?: boolean;
	confirmed_style?: (StylePreview & { desc: string }) | null;
	assets?: Asset[];
	review_drafts?: Record<string, DraftDocument | null>;
}

export type Purpose = 'stage' | 'final' | 'delivered';

/** A change request: the roster page it names, that page's file, and the words as typed. */
export interface PageRequest {
	index: number | null;
	file: string | null;
	text: string;
}
