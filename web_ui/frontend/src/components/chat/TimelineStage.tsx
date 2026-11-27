import { BookOpen, Check, FilePenLine, Info, Search, Sparkles, Wrench, type LucideIcon } from 'lucide-react';

import { useTranslation } from '@/i18n/useI18n';
import { cn } from '@/lib/utils';

export type TimelineStageKind = 'thinking' | 'read' | 'grep' | 'edit' | 'done' | 'system' | 'tool';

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
}: {
	stage: TimelineStageKind;
	className?: string;
}) {
	const { t } = useTranslation();
	const Icon = stageIcons[stage];
	return (
		<span
			data-timeline-stage={stage}
			className={cn(
				'inline-flex h-5 shrink-0 items-center gap-1.5 text-xs font-normal',
				stage === 'done' ? 'text-semantic-success' : 'text-muted-foreground',
				className,
			)}
		>
			<Icon aria-hidden="true" className="size-3.5 shrink-0" />
			{t(`timeline.${stage}`)}
		</span>
	);
}
