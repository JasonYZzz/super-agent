import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowUp, Copy, FolderDown, Download, FileText, Folder, RefreshCw } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';

import { client } from '@/api/client';
import { assistantScope, runApi } from '@/api/runs';
import { DocumentPreview } from '@/components/dialog/DocumentPreview';
import { ProjectDesk } from '@/components/projects/ProjectDesk';
import { Button } from '@/components/ui/button';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { DocumentDrawerContext } from '@/hooks/useDocumentDrawer';
import { groupOutputs, useOutputs, useProjects, type Output } from '@/hooks/useProjects';
import { useTranslation } from '@/i18n/useI18n';
import { canPreview } from '@/lib/document-preview';

function loadOutput(file: Output, signal: AbortSignal) {
	return file.run_id
		? runApi.file(file.run_id, file.path, signal)
		: client.stream('/workspace/files', {
				params: {
					agent_id: file.agent_id,
					session_id: file.session_id,
					path: file.path,
				},
				signal,
				silent: true,
			});
}

export function OutputRow({
	file,
	versions,
	compact = false,
	projectId,
}: {
	file: Output;
	versions?: Output[];
	compact?: boolean;
	projectId?: string;
}) {
	const { t } = useTranslation();
	const name = file.name.replace(/[\\/]/g, '-');
	const load = (signal: AbortSignal) => loadOutput(file, signal);
	const cache = useQueryClient();
	const save = useMutation({
		mutationFn: async () => {
			const saved = await client.post<{ name: string }>('/projects/' + projectId + '/save', {
				session_id: file.session_id,
				agent_id: file.agent_id,
				path: file.path,
				run_id: file.run_id,
			});
			await cache.invalidateQueries({ queryKey: ['project-content'] });
			toast.success(t('projects.saved', { name: saved.name }));
		},
	});
	const download = useMutation({
		mutationFn: async () => {
			const url = URL.createObjectURL(
				await (await load(new AbortController().signal)).blob(),
			);
			const link = document.createElement('a');
			link.href = url;
			link.download = name;
			link.click();
			setTimeout(() => URL.revokeObjectURL(url), 30000);
		},
		onError: () => toast.error(t('run.delivery.downloadFailed', { name })),
	});
	const preview = canPreview(name);
	const details = [
		compact
			? file.agent
			: name.endsWith('.md')
				? 'Markdown'
				: name.split('.').pop()?.toUpperCase(),
		file.version > 1 || (versions?.length ?? 0) > 1 ? 'v' + file.version : null,
		file.size ? (file.size / 1024).toFixed(1) + ' KB' : null,
		compact && file.created ? new Date(file.created * 1000).toLocaleDateString() : null,
	]
		.filter(Boolean)
		.join(' · ');
	const row = (
		<button
			type="button"
			className="flex min-w-0 flex-1 items-center gap-3 rounded-lg px-2 py-2.5 text-left hover:bg-muted/60"
			title={name}
			aria-label={t(preview ? 'documents.previewName' : 'run.delivery.downloadFile', {
				name,
			})}
			onClick={preview ? undefined : () => download.mutate()}
		>
			<span className="grid size-9 shrink-0 place-items-center rounded-lg bg-muted">
				<FileText className="size-4 text-muted-foreground" />
			</span>
			<span className="grid min-w-0 flex-1 gap-1">
				<span className="line-clamp-2 wrap-anywhere text-sm font-medium">{name}</span>
				<span className="truncate text-xs text-muted-foreground">{details}</span>
			</span>
			{!compact && preview && (
				<span className="text-sm text-muted-foreground">
					{t('knowledge.documentDetail.previewTab')}
				</span>
			)}
		</button>
	);
	return (
		<div
			className={
				compact
					? 'flex min-w-0 items-center'
					: 'my-3 flex min-w-0 items-center rounded-xl border bg-card p-1.5'
			}
		>
			{preview ? (
				<DocumentPreview
					name={name}
					load={load}
					outputRef={file.ref}
					versions={versions?.map((v) => ({
						ref: v.ref,
						name: v.name.replace(/[\\/]/g, '-'),
						version: v.version,
						parent: versions.find((f) => f.ref && f.ref === v.parent_ref)?.version,
						load: (signal: AbortSignal) => loadOutput(v, signal),
					}))}
				>
					{row}
				</DocumentPreview>
			) : (
				row
			)}
			{projectId && (
				<Button
					size="icon-sm"
					variant="ghost"
					disabled={save.isPending}
					aria-label={t('projects.save')}
					tooltip={t('projects.save')}
					onClick={() => save.mutate()}
				>
					<FolderDown />
				</Button>
			)}
			<Button
				size="icon-sm"
				variant="ghost"
				disabled={download.isPending}
				aria-label={t('run.delivery.downloadFile', { name })}
				tooltip={t('reports.download')}
				onClick={() => download.mutate()}
			>
				<Download />
			</Button>
		</div>
	);
}

type Scope = { agent: string; session: string };
function ProjectFiles({ agent, session }: Scope) {
	const { t } = useTranslation();
	const [path, setPath] = useState('');
	const [q, setQ] = useState('');
	const listing = useQuery({
		queryKey: ['project-content', ...assistantScope(), agent, session, path, q],
		queryFn: ({ signal }) =>
			client.get<{
				path: string;
				entries: { name: string; is_dir: boolean }[];
				truncated: boolean;
			}>(
				'/workspace/composer/directory',
				{ agent_id: agent, session_id: session, path, q },
				{ signal, silent: true },
			),
		retry: false,
	});
	const browse = (next: string) => {
		setPath(next);
		setQ('');
	};
	return (
		<div className="space-y-2">
			<div className="flex items-center gap-1">
				<Button
					size="icon-sm"
					variant="ghost"
					aria-label={t('workdir.parent')}
					disabled={!path}
					onClick={() => browse(path.split('/').slice(0, -1).join('/'))}
				>
					<ArrowUp />
				</Button>
				<span className="min-w-0 flex-1 truncate text-sm" title={listing.data?.path}>
					{path || t('workdir.root')}
				</span>
				<Button
					variant="ghost"
					size="icon-sm"
					aria-label={t('panel.background.refresh')}
					onClick={() => void listing.refetch()}
				>
					<RefreshCw />
				</Button>
			</div>
			<input
				value={q}
				className="h-9 w-full rounded-md border bg-card px-3 text-sm"
				placeholder={t('projects.search')}
				aria-label={t('projects.search')}
				onChange={(e) => setQ(e.target.value)}
			/>
			{listing.isPending ? (
				<p>{t('common.loading')}</p>
			) : listing.isError ? (
				<p role="alert">{t('projects.unavailable')}</p>
			) : (
				<>
					{!listing.data.entries.length && <p>{t('workdir.empty')}</p>}
					{listing.data.entries.map((f) => {
						const rel = [path, f.name].filter(Boolean).join('/');
						const absolute = listing.data.path + '/' + f.name;
						return (
							<button
								key={rel}
								title={f.is_dir ? f.name : t('projects.copy') + ' · ' + absolute}
								className="group flex min-h-9 w-full items-center gap-2 rounded-md px-2 text-sm hover:bg-muted"
								onClick={() => {
									if (f.is_dir) browse(rel);
									else
										void navigator.clipboard.writeText(absolute).then(
											() => toast.success(t('projects.copied')),
											() => toast.error(absolute),
										);
								}}
							>
								{f.is_dir ? (
									<Folder className="size-4 shrink-0" />
								) : (
									<FileText className="size-4 shrink-0 text-muted-foreground" />
								)}
								<span className="truncate">{f.name}</span>
								{!f.is_dir && (
									<Copy className="ml-auto size-3.5 shrink-0 text-muted-foreground" />
								)}
							</button>
						);
					})}
					{listing.data.truncated && <p>{t('projects.limit')}</p>}
				</>
			)}
		</div>
	);
}

export function ProjectPanel({ agent, session }: Scope) {
	const { t } = useTranslation();
	const { current, local } = useProjects(session);
	const inventory = useOutputs(agent, session, true);
	const files = groupOutputs(inventory.data?.files ?? []);
	const tasks = inventory.data?.tasks ?? [];
	return (
		<div className="flex h-full min-h-0 flex-col gap-3 px-3 pb-3 text-sm">
			{current && (
				<div className="px-1">
					<p className="truncate font-medium">{current.name}</p>
					<ProjectDesk project={current.id} />
					{current.root ? (
						<details className="text-xs text-muted-foreground">
							<summary
								title={current.root}
								className="cursor-pointer py-1 break-all hover:text-foreground"
							>
								{current.root.split('/').pop()}
							</summary>
							<p className="max-h-24 select-text overflow-auto break-all py-1">
								{current.root}
							</p>
						</details>
					) : (
						<p className="text-xs text-muted-foreground">{t('projects.remote')}</p>
					)}
				</div>
			)}
			<Tabs defaultValue="outputs" className="min-h-0 flex-1">
				<div className="flex items-center justify-between gap-1">
					<TabsList className="flex-1">
						<TabsTrigger value="outputs">
							{t('projects.outputs')} {files.length || ''}
						</TabsTrigger>
						<TabsTrigger value="files">{t('projects.files')}</TabsTrigger>
						<TabsTrigger value="tasks">{t('projects.tasks')}</TabsTrigger>
					</TabsList>
					<Button
						size="icon-sm"
						variant="ghost"
						aria-label={t('panel.background.refresh')}
						onClick={() => void inventory.refetch()}
					>
						<RefreshCw />
					</Button>
				</div>
				{inventory.isError && <p role="alert">{t('projects.retry')}</p>}
				<TabsContent value="outputs" className="min-h-0 divide-y overflow-auto">
					{/* A split drawer narrows the chat and unmounts this dock. Use an overlay
                 here so the preview survives and focus can return to the same file. */}
					<DocumentDrawerContext.Provider value={null}>
						{files.map(([f, ...older]) => (
							<OutputRow
								key={[f.session_id, f.run_id, f.path].join(':')}
								file={f}
								versions={[f, ...older]}
								projectId={
									local && current?.root && !current.archived
										? current.id
										: undefined
								}
								compact
							/>
						))}
					</DocumentDrawerContext.Provider>
					{!files.length && !inventory.isError && (
						<p className="p-3 text-muted-foreground">
							{t(inventory.isPending ? 'common.loading' : 'projects.empty')}
						</p>
					)}
				</TabsContent>
				<TabsContent value="files" className="min-h-0 overflow-auto">
					<ProjectFiles key={current?.id ?? session} agent={agent} session={session} />
				</TabsContent>
				<TabsContent value="tasks" className="min-h-0 divide-y overflow-auto">
					{tasks.map((task) => (
						<Link
							className="block rounded-lg px-2 py-3 hover:bg-muted"
							key={task.run_id}
							to={
								'/chat/' + task.agent_id + '/' + task.session_id + '#' + task.run_id
							}
						>
							<span className="line-clamp-2 wrap-anywhere">{task.title}</span>
							<span className="text-xs text-muted-foreground">
								{task.agent} ·{' '}
								{t('run.state.' + task.state, { defaultValue: task.state })}
							</span>
						</Link>
					))}
					{!tasks.length && (
						<p className="p-3 text-muted-foreground">{t('projects.noTasks')}</p>
					)}
				</TabsContent>
			</Tabs>
		</div>
	);
}
