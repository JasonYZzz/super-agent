import type { ContentBlock } from '@agentscope-ai/agentscope/message';
import { ArrowUpRight, BookOpen, CircleHelp, FileText, Globe, Quote, X } from 'lucide-react';
import { Dialog } from 'radix-ui';
import { useId, useMemo, useState } from 'react';

import type { Run } from '@/api/runs';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { useDocumentDrawer } from '@/hooks/useDocumentDrawer';
import { useTranslation } from '@/i18n/useI18n';
import { answerSources } from '@/lib/answer-sources';

const icons = { memory: BookOpen, web: Globe, files: FileText, evidence: Quote };

export function AnswerSources({
	text,
	blocks,
	run,
}: {
	text: string;
	blocks: ContentBlock[];
	run?: Run;
}) {
	const { t } = useTranslation();
	const id = useId();
	const drawer = useDocumentDrawer();
	const [local, setLocal] = useState(false);
	const [help, setHelp] = useState(false);
	const open = drawer ? drawer.active === id : local;
	const split = drawer?.wide;
	const sources = useMemo(() => answerSources(text, blocks, run), [text, blocks, run]);
	if (!sources.length) return null;
	return (
		<Dialog.Root
			open={open}
			modal={!split}
			onOpenChange={(next) => {
				setHelp(false);
				if (drawer) drawer.select(next ? id : null);
				else setLocal(next);
			}}
		>
			<Tooltip delayDuration={250}>
				<TooltipTrigger asChild>
					<Dialog.Trigger asChild>
						<Button
							type="button"
							size="icon-xs"
							variant="ghost"
							className="text-muted-foreground"
							aria-label={t('sources.title')}
						>
							<BookOpen className="size-4" />
						</Button>
					</Dialog.Trigger>
				</TooltipTrigger>
				<TooltipContent
					side="bottom"
					sideOffset={6}
					className="rounded-full font-medium shadow-md"
				>
					{t('sources.title')}
				</TooltipContent>
			</Tooltip>
			<Dialog.Portal>
				{!split && <Dialog.Overlay className="fixed inset-0 z-50 bg-black/20" />}
				<Dialog.Content
					data-source-drawer={split ? 'split' : 'overlay'}
					onInteractOutside={(event) => {
						if (split) event.preventDefault();
					}}
					className="fixed inset-y-0 right-0 z-50 flex w-full flex-col overflow-hidden border-l bg-card text-foreground shadow-lg outline-none sm:inset-y-2 sm:right-2 sm:w-[min(26rem,96vw)] sm:rounded-2xl sm:border motion-safe:data-open:animate-in motion-safe:data-open:slide-in-from-right-6"
				>
					<header className="flex h-14 shrink-0 items-center gap-1 border-b px-3">
						<Dialog.Title className="text-sm font-semibold">
							{t('sources.title')}
						</Dialog.Title>
						<Dialog.Description className="sr-only">
							{t('sources.help')}
						</Dialog.Description>
						<Button
							type="button"
							variant="ghost"
							size="icon-xs"
							className="text-muted-foreground"
							aria-label={t('sources.help')}
							aria-expanded={help}
							onClick={() => setHelp(!help)}
						>
							<CircleHelp className="size-4" />
						</Button>
						<Dialog.Close asChild>
							<Button
								type="button"
								variant="ghost"
								size="icon-xs"
								className="ml-auto"
								aria-label={t('sources.close')}
							>
								<X className="size-4" />
							</Button>
						</Dialog.Close>
					</header>
					{help && (
						<p className="border-b bg-muted/50 px-4 py-3 text-xs leading-5 text-muted-foreground">
							{t('sources.help')}
						</p>
					)}
					<div
						key={id}
						className="min-h-0 flex-1 space-y-6 overflow-y-auto overscroll-contain px-3 py-4"
					>
						{(['memory', 'web', 'files', 'evidence'] as const).map((group) => {
							const items = sources.filter((s) => s.group === group);
							const Icon = icons[group];
							return (
								items.length > 0 && (
									<section key={group}>
										<h3 className="mb-2 px-1 text-sm font-medium">
											{t('sources.' + group)}{' '}
											<span className="font-normal text-muted-foreground">
												{' '}
												· {items.length}
											</span>
										</h3>
										<ul>
											{items.map((s, i) => {
												const body = (
													<>
														<div className="mb-1.5 flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
															<Icon
																className="size-3.5 shrink-0"
																aria-hidden
															/>
															<span className="truncate">
																{s.host || t('sources.' + group)}
															</span>
															<span className="ml-auto shrink-0">
																{t('sources.' + s.origin)}
															</span>
															{s.href && (
																<ArrowUpRight
																	className="size-3.5 shrink-0"
																	aria-hidden
																/>
															)}
														</div>
														<p className="text-sm font-semibold leading-5 wrap-anywhere">
															{s.title}
														</p>
														{s.excerpt && (
															<p className="mt-1 line-clamp-3 text-sm leading-5 wrap-anywhere text-muted-foreground">
																{s.excerpt}
															</p>
														)}
													</>
												);
												return (
													<li key={i}>
														{s.href ? (
															<a
																className="block rounded-xl p-3 hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
																href={s.href}
																rel="noreferrer noopener"
																target="_blank"
															>
																{body}
															</a>
														) : (
															<div className="p-3">{body}</div>
														)}
													</li>
												);
											})}
										</ul>
									</section>
								)
							);
						})}
					</div>
				</Dialog.Content>
			</Dialog.Portal>
		</Dialog.Root>
	);
}
