/**
 * Stage vocabulary and colour mapping for the execution timeline.
 *
 * Kept apart from `TimelineStage.tsx` so that file exports components only:
 * mixing a plain function export into a component module breaks React Fast
 * Refresh, which the lint rule `react-refresh/only-export-components` flags.
 */

export type TimelineStageKind =
	| 'thinking'
	| 'read'
	| 'grep'
	| 'edit'
	| 'done'
	| 'system'
	| 'tool';

/**
 * Text-safe colour per stage. The pastel in `--timeline-*` is a fill for
 * dots and rails only: #dfa88f on white is 2.1:1, which fails contrast at
 * 12px labels. Each stage therefore gets its `-ink` darkening of the same
 * hue, so the row stays colour-coded but legible.
 *
 * `done` deliberately stays on semantic green rather than the gold in
 * DESIGN-cursor.md: green is this app's success signal everywhere else, and
 * a run's completion is the one state a user scans for. Gold here would
 * make "finished" read as "warning".
 */
export const stageInk: Record<TimelineStageKind, string> = {
	thinking: 'text-timeline-thinking-ink',
	read: 'text-timeline-read-ink',
	grep: 'text-timeline-grep-ink',
	edit: 'text-timeline-edit-ink',
	done: 'text-semantic-success',
	system: 'text-timeline-system-ink',
	tool: 'text-timeline-tool-ink',
};

/** The pastel fill for a stage's node on the timeline rail. */
export const stageFill: Record<TimelineStageKind, string> = {
	thinking: 'bg-timeline-thinking',
	read: 'bg-timeline-read',
	grep: 'bg-timeline-grep',
	edit: 'bg-timeline-edit',
	done: 'bg-semantic-success',
	system: 'bg-timeline-system',
	tool: 'bg-timeline-tool',
};

/**
 * Which timeline stage a tool call belongs to. Kept next to the palette so
 * a new tool cannot pick up a colour that disagrees with the one its group
 * header already shows in `ASMessageBubble`.
 */
export function stageForToolName(name: string): TimelineStageKind {
	if (name === 'Read') return 'read';
	if (name === 'Edit' || name === 'Write') return 'edit';
	if (name === 'Grep' || name === 'Glob') return 'grep';
	return 'tool';
}

/** Stage order for a summary row, so the same run always reads the same way. */
export const stageOrder: TimelineStageKind[] = [
	'thinking',
	'read',
	'grep',
	'edit',
	'tool',
	'system',
	'done',
];
