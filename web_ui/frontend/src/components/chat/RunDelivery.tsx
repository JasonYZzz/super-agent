import {
	Archive,
	ChevronRight,
	Download,
	FileText,
	LoaderCircle,
	TriangleAlert,
} from 'lucide-react';
import { useState } from 'react';

import { runApi, runLabel, type Run } from '@/api/runs';
import { CopyButton } from '@/components/chat/ASMessageBubble';
import { Markdown } from '@/components/markdown';
import { Button } from '@/components/ui/button';
import { useTranslation } from '@/i18n/useI18n';

const formats: Record<string, string> = {
	html: 'HTML',
	docx: 'Word',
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
}: {
	run: Run & { result: NonNullable<Run['result']> };
	title: string;
	/** The conclusion is the reply's own closing text and is already shown in the conversation. */
	answered?: boolean;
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
		<div className="group/message flex min-w-0 items-start gap-2">
			<div className="min-w-0 flex-1 wrap-anywhere">
				<Markdown mode="static">{result.conclusion}</Markdown>
			</div>
			<CopyButton text={result.conclusion} />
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
			<p>{t('run.delivery.coverage', { count: result.coverage.n_analyzed.toLocaleString() })}</p>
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
		<article className="min-w-0 overflow-hidden rounded-[12px] border border-border bg-card">
			<header className="grid gap-2.5 px-4 py-4 sm:px-5">
				<div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-1">
					<h3 className="text-lg font-semibold tracking-tight">
						{title || t('run.delivery.title')}
					</h3>
					<span
						className={`rounded-full px-2.5 py-1 text-[11px] font-semibold uppercase tracking-[0.08em] ${
							result.quality === 'with_warnings' || result.quality === 'partial'
								? 'bg-semantic-warning/10 text-semantic-warning'
								: 'bg-surface-strong text-foreground'
						}`}
					>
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
				<div className="border-t">
					<div className="flex flex-wrap items-center justify-between gap-2 bg-muted/50 px-4 py-3 sm:px-5">
						<div className="flex min-w-0 flex-1 basis-44 items-center gap-2.5">
							<FileText
								aria-hidden="true"
								className="size-[18px] shrink-0 text-muted-foreground"
							/>
							<p className="min-w-0 wrap-anywhere text-sm font-medium">
								{primary.split('/').at(-1)}
							</p>
						</div>
						<div className="flex flex-wrap items-center gap-2">
							<Button
								size="default"
								disabled={downloading !== null}
								onClick={() => void download(primary)}
							>
								{downloading === primary ? (
									<LoaderCircle className="motion-safe:animate-spin" />
								) : (
									<Download />
								)}
								{downloading === primary
									? t('run.delivery.downloading')
									: t('run.delivery.download', {
											format: fileFormat(primary) || t('run.delivery.file'),
										})}
							</Button>
							<Button
								size="default"
								variant="outline"
								disabled={downloading !== null}
								onClick={() => void download()}
							>
								{downloading === '' ? (
									<LoaderCircle className="motion-safe:animate-spin" />
								) : (
									<Archive />
								)}
								{downloading === ''
									? t('run.delivery.downloading')
									: t('run.delivery.downloadZip')}
							</Button>
						</div>
					</div>
					<ul className="divide-y px-4 sm:px-5">
						{files
							.filter((path) => path !== primary)
							.map((path) => (
								<li key={path}>
									<Button
										variant="ghost"
										className="h-auto min-h-10 w-full justify-start gap-2.5 px-0 text-left hover:bg-muted/50"
										aria-label={t('run.delivery.downloadFile', {
											name: path.split('/').at(-1),
										})}
										title={path}
										disabled={downloading !== null}
										onClick={() => void download(path)}
									>
										<FileText
											aria-hidden="true"
											className="text-muted-foreground"
										/>
										<span className="min-w-0 flex-1 whitespace-normal wrap-anywhere py-1">
											{path.split('/').at(-1)}
										</span>
										<span className="text-xs font-normal text-muted-foreground">
											{fileFormat(path)}
										</span>
										{downloading === path ? (
											<LoaderCircle className="motion-safe:animate-spin" />
										) : (
											<Download className="text-muted-foreground" />
										)}
									</Button>
								</li>
							))}
					</ul>
				</div>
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
				<div className="border-t px-4 pt-2 pb-1 sm:px-5">
					{caveats}
					{evidence}
				</div>
			)}
		</article>
	);
}
