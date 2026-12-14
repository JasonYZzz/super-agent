import type { ContentBlock } from '@agentscope-ai/agentscope/message';
import {
	Archive,
	ChevronRight,
	Download,
	Ellipsis,
	FileText,
	Presentation,
	LoaderCircle,
	TriangleAlert,
} from 'lucide-react';
import { useState } from 'react';

import { AnswerSources } from './AnswerSources';
import { runApi, runLabel, type Run } from '@/api/runs';
import { CopyButton } from '@/components/chat/MessageActions';
import { DocumentPreview } from '@/components/dialog/DocumentPreview';
import { Markdown } from '@/components/markdown';
import { Button } from '@/components/ui/button';
import {
	DropdownMenu,
	DropdownMenuTrigger,
	DropdownMenuContent,
	DropdownMenuItem,
} from '@/components/ui/dropdown-menu';
import { useTranslation } from '@/i18n/useI18n';
import { canPreview } from '@/lib/document-preview';

const formats: Record<string, string> = {
	html: 'HTML',
	doc: 'Word',
	docx: 'Word',
	xls: 'Excel',
	xlsx: 'Excel',
	ppt: 'PowerPoint',
	md: 'Markdown',
	json: 'JSON',
	pptx: 'PowerPoint',
	pdf: 'PDF',
};

function fileFormat(path: string) {
	const extension = path.split('.').at(-1)?.toLowerCase() ?? '';
	return formats[extension] ?? extension.toUpperCase();
}

export function RunDelivery({
	run,
	title,
	answered = false,
	sourceBlocks = [],
}: {
	run: Run & { result: NonNullable<Run['result']> };
	title: string;
	/** The conclusion is the reply's own closing text and is already shown in the conversation. */
	answered?: boolean;
	sourceBlocks?: ContentBlock[];
}) {
	const { t } = useTranslation();
	const { result } = run;
	const [downloading, setDownloading] = useState<string | null>(null);
	const [error, setError] = useState('');
	const files = result.delivery ?? [];
	const primary = files.find((path) => path.toLowerCase().endsWith('.html')) ?? files[0];
	const limitations =
		typeof result.limitations === 'string'
			? result.limitations
				? [result.limitations]
				: []
			: (result.limitations?.map((item) => item.message) ?? []);
	const notes = [...new Set([...(result.warnings ?? []), ...limitations])];
	const review = result.validation?.interpretation === 'human_review_required';
	const partial = result.quality === 'partial';
	const hasEvidence = Boolean(result.evidence?.length || result.checks?.length);
	const packaged = files.length > 0 || result.kind === 'workspace' || !!title;

	async function download(path?: string) {
		const name = path?.split('/').at(-1) ?? t('run.delivery.packageFallback');
		setDownloading(path ?? '');
		setError('');
		try {
			await runApi.download(run.id, path);
		} catch {
			setError(t('run.delivery.downloadFailed', { name }));
		} finally {
			setDownloading(null);
		}
	}

	const text = !answered && result.conclusion && (
		<div className="group/message flex min-w-0 flex-col items-start gap-1">
			<div className="w-full min-w-0 wrap-anywhere">
				<Markdown mode="static">{result.conclusion}</Markdown>
			</div>
			<div className="flex items-center">
				<CopyButton text={result.conclusion} />
				<AnswerSources text={result.conclusion} blocks={sourceBlocks} run={run} />
			</div>
		</div>
	);
	const evidence = hasEvidence && (
		<details className="group/disclosure text-sm">
			<summary className="flex min-h-10 cursor-pointer list-none items-center gap-2 rounded-md font-medium outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
				<ChevronRight
					aria-hidden="true"
					className="size-3.5 shrink-0 text-muted-foreground motion-safe:transition-transform group-open/disclosure:rotate-90"
				/>
				{t('run.delivery.evidence')}
			</summary>
			<div className="space-y-2 pb-3 pl-6 wrap-anywhere leading-relaxed text-muted-foreground">
				{result.evidence?.map((item, index) => (
					<blockquote key={index}>
						{item.source} · {item.quote}
					</blockquote>
				))}
				{result.checks?.map((item) => {
					const quote = run.plan?.[item.rule - 1]?.quote;
					return (
						<p key={item.rule}>
							{quote ? `${quote} · ` : ''}
							{item.finding}
							{t('run.delivery.quoteRef', { index: item.evidence_index })}
						</p>
					);
				})}
			</div>
		</details>
	);
	const caveats = (
		<>
			{partial && (
				<p className="flex items-start gap-2 py-2 text-sm font-medium text-semantic-warning">
					<TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
					{t('run.delivery.partial')}
				</p>
			)}
			{review && (
				<p className="flex items-start gap-2 py-2 text-sm font-medium text-semantic-warning">
					<TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
					{t('run.delivery.review')}
				</p>
			)}
			{notes.length > 0 && (
				<details className="group/disclosure text-sm">
					<summary className="flex min-h-10 cursor-pointer list-none items-center gap-2 rounded-md font-medium outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
						<ChevronRight
							aria-hidden="true"
							className="size-3.5 shrink-0 text-muted-foreground motion-safe:transition-transform group-open/disclosure:rotate-90"
						/>
						{t('run.delivery.caveats')}{' '}
						<span className="font-normal text-muted-foreground">
							{t('run.delivery.caveatsCount', { count: notes.length })}
						</span>
					</summary>
					<ul className="list-disc space-y-2 pb-3 pl-9 wrap-anywhere leading-relaxed text-muted-foreground">
						{notes.map((note) => (
							<li key={note}>{note}</li>
						))}
					</ul>
				</details>
			)}
		</>
	);
	const hasCaveats = partial || review || notes.length > 0;
	if (!packaged) {
		const coverage = result.coverage?.n_analyzed != null && (
			<p>
				{t('run.delivery.coverage', { count: result.coverage.n_analyzed.toLocaleString() })}
			</p>
		);
		const parts = [text, coverage, hasCaveats && caveats, evidence].filter(Boolean);
		return parts.length ? (
			<article className="min-w-0 space-y-2 border-t pt-3">
				<p className="text-[11px] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
					{t('run.deliveryLabel')}
				</p>
				{parts}
			</article>
		) : null;
	}
	return (
		<article className="min-w-0 space-y-4 pb-2">
			<header className="grid gap-3">
				<div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-1">
					<h3 className="min-w-0 wrap-anywhere text-lg font-medium tracking-tight">
						{title || t('run.delivery.title')}
					</h3>
					<span
						className={`inline-flex items-center gap-1.5 py-1 text-xs ${
							result.quality === 'with_warnings' || result.quality === 'partial'
								? 'text-semantic-warning'
								: 'text-muted-foreground'
						}`}
					>
						<span aria-hidden="true" className="size-1.5 rounded-full bg-current" />
						{runLabel(run, t)}
					</span>
				</div>
				{text}
				{result.coverage?.n_analyzed != null && (
					<p className="text-sm text-muted-foreground">
						{t('run.delivery.coverage', {
							count: (
								<strong className="font-semibold tabular-nums text-foreground">
									{result.coverage.n_analyzed.toLocaleString()}
								</strong>
							),
						})}
					</p>
				)}
			</header>
			{primary && (
				<ul className="divide-y divide-border/70 overflow-hidden rounded-xl border border-border/80 bg-card">
					{[primary, ...files.filter((path) => path !== primary)].map((path) => {
						const name = path.split('/').at(-1) || path;
						const FileIcon =
							fileFormat(path) === 'PowerPoint' ? Presentation : FileText;
						const previewable = canPreview(path);
						const action = t(
							previewable ? 'documents.previewName' : 'run.delivery.downloadFile',
							{ name },
						);
						const row = (
							<button
								type="button"
								className="flex min-h-12 min-w-0 flex-1 items-center gap-3 px-4 py-2.5 text-left text-sm outline-none transition-colors hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
								aria-label={action}
								title={action}
								disabled={!previewable && downloading !== null}
								onClick={previewable ? undefined : () => void download(path)}
							>
								<span className="grid size-10 shrink-0 place-items-center rounded-lg bg-muted">
									<FileIcon
										aria-hidden="true"
										className="size-5 text-muted-foreground"
									/>
								</span>
								<span className="grid min-w-0 flex-1 gap-0.5">
									<span className="truncate font-medium" title={name}>
										{name}
									</span>
									<span className="text-xs text-muted-foreground">
										{fileFormat(path)}
									</span>
								</span>
								{!previewable && (
									<Download
										aria-hidden="true"
										className="size-3.5 text-muted-foreground"
									/>
								)}
							</button>
						);
						return (
							<li className="flex items-stretch" key={path}>
								{previewable ? (
									<DocumentPreview
										name={path}
										load={(signal) => runApi.file(run.id, path, signal)}
									>
										{row}
									</DocumentPreview>
								) : (
									row
								)}
								<DropdownMenu>
									<DropdownMenuTrigger asChild>
										<Button
											variant="ghost"
											size="icon"
											className="my-auto mr-1 size-11 text-muted-foreground"
											disabled={downloading !== null}
											aria-label={t('run.delivery.fileActions', { name })}
											title={t('run.delivery.fileActions', { name })}
										>
											{downloading === path ||
											(downloading === '' && path === primary) ? (
												<LoaderCircle className="motion-safe:animate-spin" />
											) : (
												<Ellipsis />
											)}
										</Button>
									</DropdownMenuTrigger>
									<DropdownMenuContent align="end">
										<DropdownMenuItem onSelect={() => void download(path)}>
											<Download />
											{t('run.delivery.download', {
												format: fileFormat(path) || t('run.delivery.file'),
											})}
										</DropdownMenuItem>
										<DropdownMenuItem onSelect={() => void download()}>
											<Archive />
											{t('run.delivery.downloadZip')}
										</DropdownMenuItem>
									</DropdownMenuContent>
								</DropdownMenu>
							</li>
						);
					})}
				</ul>
			)}
			{error && (
				<p
					role="alert"
					className="border-t px-4 py-3 wrap-anywhere text-sm text-destructive sm:px-5"
				>
					{error}
				</p>
			)}
			{(hasCaveats || hasEvidence) && (
				<div className="border-t pt-2">
					{caveats}
					{evidence}
				</div>
			)}
		</article>
	);
}
