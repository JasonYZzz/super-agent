import { BookText, File, Folder, FolderOpen, Monitor, Wrench } from 'lucide-react';
import { useEffect, useRef } from 'react';

import type { useComposerReferences } from '@/hooks/useComposerReferences';
import { useTranslation } from '@/i18n/useI18n';
import { cn } from '@/lib/utils';

const ICONS = {
	browse: FolderOpen,
	folder: Folder,
	file: File,
	skill: BookText,
	plugin: Wrench,
	mcp: Wrench,
	client: Monitor,
};

export function ComposerPicker({ picker }: { picker: ReturnType<typeof useComposerReferences> }) {
	const { t } = useTranslation();
	const selected = useRef<HTMLButtonElement>(null);
	const selectedOptionId = picker.options[picker.index]?.id;
	useEffect(() => {
		selected.current?.scrollIntoView({ block: 'nearest' });
	}, [selectedOptionId]);

	const workspace = picker.kind === 'workspace';
	const title = t(workspace ? 'composer.workspace' : 'composer.capabilities');
	return (
		<div className="gap-2">
			<div className="flex items-center gap-2 px-2 pb-2">
				<span className="shrink-0 font-medium">{title}</span>
				{workspace && (
					<span className="truncate text-xs text-muted-foreground" title={picker.folder}>
						{picker.folder || t('composer.root')}
					</span>
				)}
			</div>
			<div
				role="listbox"
				id={picker.listId}
				aria-label={title}
				className="max-h-[min(15rem,38vh)] space-y-0.5 overflow-y-auto"
			>
				{picker.options.map((option, index) => {
					const Icon = ICONS[option.kind];
					const active = index === picker.index;
					return (
						<button
							key={option.id}
							ref={active ? selected : undefined}
							id={picker.listId + '-' + index}
							type="button"
							tabIndex={-1}
							role="option"
							aria-selected={active}
							onMouseDown={(event) => event.preventDefault()}
							disabled={Boolean(picker.installingSkill)}
							onClick={() => void picker.choose(option)}
							className={cn(
								'flex w-full min-w-0 items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-accent',
								active && 'bg-accent',
							)}
						>
							<Icon className="size-4 shrink-0 text-muted-foreground" />
							<span className="min-w-0 flex-1">
								<span className="block truncate">{option.label}</span>
								{option.detail && (
									<span className="block truncate text-xs text-muted-foreground">
										{option.detail}
									</span>
								)}
							</span>
							{option.kind !== 'browse' && (
								<span className="shrink-0 text-xs text-muted-foreground">
									{t(
										option.libraryId
											? 'composer.installSkill'
											: 'composer.' + option.kind,
									)}
								</span>
							)}
						</button>
					);
				})}
			</div>
			{picker.installingSkill && (
				<p role="status" className="px-2 py-1 text-xs text-muted-foreground">
					{t('composer.installingSkill', { name: picker.installingSkill })}
				</p>
			)}
			{picker.error && (
				<p role="alert" className="px-2 py-1 text-xs text-destructive">
					{picker.error}
				</p>
			)}
			{!picker.installingSkill &&
				!picker.error &&
				(picker.loading || !picker.options.length || picker.truncated) && (
					<p role="status" className="px-2 py-1 text-xs text-muted-foreground">
						{t(
							picker.loading
								? 'common.loading'
								: picker.truncated
									? 'composer.filterMore'
									: workspace
										? 'composer.noFiles'
										: 'composer.noTools',
						)}
					</p>
				)}
		</div>
	);
}
