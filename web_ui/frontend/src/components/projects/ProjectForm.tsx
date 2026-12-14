import { useMutation } from '@tanstack/react-query';
import {
	Check,
	ChevronDown,
	ChevronRight,
	Folder,
	FolderOpen,
	FolderPlus,
	Loader2,
	X,
} from 'lucide-react';
import { useRef, useState } from 'react';

import { client } from '@/api/client';
import { WorkingDirectoryDialog } from '@/components/dialog/WorkingDirectoryDialog';
import { Button } from '@/components/ui/button';
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogHeader,
	DialogTitle,
	DialogFooter,
} from '@/components/ui/dialog';
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuTrigger,
	DropdownMenuItem,
} from '@/components/ui/dropdown-menu';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { useProjects, type Project } from '@/hooks/useProjects';
import { useTranslation } from '@/i18n/useI18n';
import { cn } from '@/lib/utils';

export function ProjectForm({
	agent,
	session,
	edit,
	onClose,
	attach = false,
	afterCreate,
}: {
	agent: string | null;
	session: string | null;
	edit?: Project;
	onClose: () => void;
	attach?: boolean;
	afterCreate?: (id: string) => void;
}) {
	const { t } = useTranslation();
	const { local, refresh, move } = useProjects();
	const [source, setSource] = useState<'device' | 'path' | 'managed'>(
		local ? 'device' : 'managed',
	);
	const chooseButton = useRef<HTMLButtonElement>(null);
	const [root, setRoot] = useState(edit?.root ?? '');
	const [customName, setCustomName] = useState<string | null>(edit?.name ?? null);
	const [notes, setNotes] = useState(edit?.notes ?? '');
	const [created, setCreated] = useState('');
	const isFolder = local && !edit && source !== 'managed';
	const path = isFolder ? (source === 'path' ? root.trim() : root) : '';
	const leaf =
		path
			.replace(/[\\/]+$/, '')
			.split(/[\\/]/)
			.pop()
			?.trim() ?? '';
	const defaultName = Array.from(leaf).slice(0, 100).join('');
	const name = customName?.trim() || defaultName;
	function selectFolder(next: string) {
		setRoot(next);
		setCustomName((previous) => (previous?.trim() ? previous : null));
	}
	const picker = useMutation({
		mutationFn: () =>
			client.post<{ root: string | null }>('/projects/choose-folder', {}, undefined, {
				silent: true,
			}),
		onSuccess: ({ root }) => {
			if (root) {
				selectFolder(root);
				setSource('device');
			}
		},
		onError: () => setSource('path'),
	});
	const save = useMutation({
		mutationFn: async () => {
			if (edit) await client.patch('/projects/' + edit.id, { name, notes });
			else {
				const id =
					created ||
					(
						await client.post<{ id: string }>(
							'/projects',
							{
								name: customName?.trim() || undefined,
								notes,
								root: path || null,
							},
							undefined,
							{ silent: true },
						)
					).id;
				setCreated(id);
				if (attach) {
					await move(agent!, session!, id);
					onClose();
					return;
				}
				afterCreate?.(id);
			}
			await refresh();
			onClose();
		},
	});
	const busy = save.isPending || picker.isPending;
	const canSubmit = !busy && !!name && (!isFolder || !!path);
	const instructions = (
		<label className="grid gap-2 text-sm">
			<span className={edit ? '' : 'sr-only'}>{t('projects.notes')}</span>
			<Textarea
				disabled={!!created || busy}
				maxLength={3000}
				rows={4}
				value={notes}
				placeholder={t('projects.notesHint')}
				onChange={(e) => setNotes(e.target.value)}
			/>
		</label>
	);
	return (
		<Dialog
			open
			onOpenChange={(v) => {
				if (!v && !save.isPending) onClose();
			}}
		>
			<DialogContent
				onOpenAutoFocus={(event) => {
					if (chooseButton.current) {
						event.preventDefault();
						chooseButton.current.focus();
					}
				}}
				className="max-h-[90dvh] gap-4 overflow-auto shadow-none! sm:max-w-lg"
			>
				<DialogHeader>
					<DialogTitle className="text-xl">
						{t(
							edit
								? 'projects.settings'
								: attach
									? 'projects.fromChat'
									: 'projects.create',
						)}
					</DialogTitle>
					<DialogDescription className={local && !attach ? 'sr-only' : ''}>
						{t(
							attach
								? 'projects.moveHint'
								: local
									? 'projects.hint'
									: 'projects.remote',
						)}
					</DialogDescription>
				</DialogHeader>
				<form
					className="grid min-w-0 gap-4"
					onSubmit={(e) => {
						e.preventDefault();
						if (canSubmit) save.mutate();
					}}
				>
					<label className="flex h-12 min-w-0 items-center rounded-xl border border-input bg-card">
						<span className="grid w-12 shrink-0 place-items-center border-r border-input text-muted-foreground">
							<Folder className="size-5" />
						</span>
						<Input
							aria-label={t('projects.name')}
							placeholder={
								defaultName ||
								t(isFolder ? 'projects.optionalName' : 'projects.name')
							}
							autoFocus={!isFolder}
							required={!isFolder}
							disabled={!!created || busy}
							maxLength={100}
							className="h-full min-w-0 border-0 bg-transparent text-base shadow-none"
							value={customName ?? defaultName}
							onChange={(e) => setCustomName(e.target.value)}
						/>
					</label>
					{local && (
						<div className="grid min-w-0 gap-2">
							<div className="text-sm font-medium">{t('projects.source')}</div>
							{edit ? (
								<p className="rounded-xl border p-3 text-sm break-all">
									{root || t('projects.managed')}
								</p>
							) : (
								<div className="flex min-w-0 flex-col items-center gap-2 rounded-xl border border-input px-3 py-4">
									<DropdownMenu>
										<DropdownMenuTrigger asChild>
											<Button
												type="button"
												className="max-w-full font-normal"
												variant="ghost"
												size="sm"
												disabled={busy || !!created}
											>
												{t('projects.' + source)}
												<ChevronDown className="size-3.5" />
											</Button>
										</DropdownMenuTrigger>
										<DropdownMenuContent align="center">
											{(['device', 'path', 'managed'] as const).map(
												(mode) => (
													<DropdownMenuItem
														key={mode}
														onSelect={() => {
															picker.reset();
															save.reset();
															if (
																mode === 'device' &&
																source === 'path'
															)
																selectFolder('');
															setSource(mode);
														}}
													>
														<Check
															className={cn(
																'size-4',
																mode !== source && 'opacity-0',
															)}
														/>
														{t('projects.' + mode)}
													</DropdownMenuItem>
												),
											)}
										</DropdownMenuContent>
									</DropdownMenu>
									{source === 'device' && (
										<>
											{root && (
												<div className="flex w-full min-w-0 items-center gap-3 rounded-lg bg-muted/60 p-3">
													<FolderOpen className="size-5 shrink-0 text-muted-foreground" />
													<div className="grid min-w-0 flex-1 gap-1">
														<span className="truncate font-medium">
															{leaf}
														</span>
														<span className="max-h-24 overflow-auto text-xs leading-5 break-all text-muted-foreground">
															{root}
														</span>
													</div>
													<Button
														type="button"
														size="icon-sm"
														variant="ghost"
														disabled={busy || !!created}
														aria-label={t('projects.removeFolder')}
														onClick={() => {
															selectFolder('');
															save.reset();
														}}
													>
														<X />
													</Button>
												</div>
											)}
											<Button
												type="button"
												variant="ghost"
												ref={chooseButton}
												className="h-9 rounded-full bg-muted px-4"
												disabled={busy || !!created}
												onClick={() => {
													save.reset();
													picker.mutate();
												}}
											>
												{picker.isPending ? (
													<Loader2 className="animate-spin" />
												) : (
													<FolderPlus />
												)}
												{t(
													picker.isPending
														? 'projects.choosing'
														: root
															? 'projects.change'
															: 'projects.add',
												)}
											</Button>
										</>
									)}
									{source === 'path' && (
										<>
											{picker.isError && (
												<p
													role="alert"
													className="text-sm text-destructive"
												>
													{picker.error.message}
												</p>
											)}
											<div className="flex w-full flex-wrap items-center gap-2">
												<Textarea
													aria-label={t('projects.path')}
													rows={1}
													className="max-h-32 min-h-10 min-w-36 flex-1 resize-none px-3 py-2 text-sm leading-5 break-all"
													title={root}
													placeholder={t('projects.paste')}
													disabled={busy || !!created}
													value={root}
													onChange={(e) => {
														selectFolder(
															e.target.value.replace(/[\n\r]/g, ''),
														);
														save.reset();
													}}
												/>
												{agent && session && !created && (
													<WorkingDirectoryDialog
														triggerLabel={t('projects.browse')}
														agentId={agent}
														sessionId={session}
														value={root || null}
														onChange={(path) => {
															if (path) {
																selectFolder(path);
																setSource('device');
																picker.reset();
																save.reset();
															}
														}}
													/>
												)}
											</div>
										</>
									)}
									{source === 'managed' && (
										<p className="text-sm text-muted-foreground">
											{t('projects.managedHint')}
										</p>
									)}
								</div>
							)}
						</div>
					)}
					{edit ? (
						instructions
					) : (
						<details className="group/notes">
							<summary className="flex min-h-8 cursor-pointer list-none items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden">
								<ChevronRight className="size-4 group-open/notes:rotate-90" />
								{t('projects.notes')}
							</summary>
							<div className="pt-1">{instructions}</div>
						</details>
					)}
					{save.error && (
						<p role="alert" className="text-sm text-destructive">
							{save.error.message}
						</p>
					)}
					<DialogFooter className="border-0 pt-1">
						<Button
							type="button"
							variant="ghost"
							disabled={save.isPending}
							onClick={onClose}
						>
							{t('common.cancel')}
						</Button>
						<Button
							type="submit"
							className="bg-foreground text-background hover:bg-foreground/90"
							disabled={!canSubmit}
						>
							{t(edit ? 'common.save' : 'projects.create')}
						</Button>
					</DialogFooter>
				</form>
			</DialogContent>
		</Dialog>
	);
}
