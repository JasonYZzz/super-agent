import {
	BookOpen,
	Check,
	FilePenLine,
	Info,
	Search,
	Sparkles,
	Wrench,
	type LucideIcon,
} from 'lucide-react';
import type { ReactNode } from 'react';

import { stageFill, stageInk, type TimelineStageKind } from './timeline-stage';
import { useTranslation } from '@/i18n/useI18n';
import { cn } from '@/lib/utils';

export type { TimelineStageKind };

const stageIcons: Record<TimelineStageKind, LucideIcon> = {
	thinking: Sparkles,
	read: BookOpen,
	grep: Search,
	edit: FilePenLine,
	done: Check,
	system: Info,
	tool: Wrench,
};

export function TimelineStage({
	stage,
	className,
	children,
}: {
	stage: TimelineStageKind;
	className?: string;
	/** Appended after the stage label — used for the count in a summary row. */
	children?: ReactNode;
}) {
	const { t } = useTranslation();
	const Icon = stageIcons[stage];
	return (
		<span
			data-timeline-stage={stage}
			className={cn(
				'inline-flex h-5 shrink-0 items-center gap-1.5 text-xs font-normal',
				stageInk[stage],
				className,
			)}
		>
			<Icon aria-hidden="true" className="size-3.5 shrink-0" />
			{t(`timeline.${stage}`)}
			{children}
		</span>
	);
}

/**
 * The node on the vertical rail in a run's history list. Uses the pastel
 * fill rather than the ink so a long run reads as a coloured thread down
 * the left edge, with the labels beside it staying legible.
 */
export function TimelineDot({
	stage,
	className,
}: {
	stage: TimelineStageKind;
	className?: string;
}) {
	return (
		<span
			aria-hidden="true"
			data-timeline-dot={stage}
			className={cn('size-1.5 shrink-0 rounded-full', stageFill[stage], className)}
		/>
	);
}
