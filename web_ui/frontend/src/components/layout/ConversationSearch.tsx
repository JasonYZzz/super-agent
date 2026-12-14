import { useInfiniteQuery } from '@tanstack/react-query';
import { MessageSquare, Search } from 'lucide-react';
import { useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';

import { client } from '@/api/client';
import { assistantScope } from '@/api/runs';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { ConversationSearchContext } from '@/context/ConversationSearchContext';
import { useTranslation } from '@/i18n/useI18n';
import { useGroupMode } from '@/pages/groups/data';

interface Hit {
	room?: string;
	id: string;
	agent_id: string;
	title: string | null;
	agent_name: string;
	excerpt: string;
}
export function ConversationSearch({ inChat = false }: { inChat?: boolean }) {
	const { t } = useTranslation();
	const show = useContext(ConversationSearchContext);
	return (
		<button
			type="button"
			aria-haspopup="dialog"
			onClick={show}
			aria-label={t('people.search')}
			title={t('people.search') + ' (⌘/Ctrl K)'}
			className={
				inChat
					? 'inline-flex size-9 items-center justify-center rounded-lg hover:bg-muted'
					: 'flex min-h-12 w-full flex-col items-center justify-center gap-1 rounded-lg text-[11px] hover:bg-sidebar-accent'
			}
		>
			<Search size={16} />
			{!inChat && t('desk.searchShort')}
		</button>
	);
}

export function ConversationSearchProvider({ children }: { children: ReactNode }) {
	const { t } = useTranslation();
	const trigger = useRef<HTMLElement | null>(null);
	const [open, setOpen] = useState(false);
	const [input, setInput] = useState('');
	const [term, setTerm] = useState('');
	const list = useRef<HTMLDivElement>(null);
	useEffect(() => {
		const timer = setTimeout(() => setTerm(input.trim()), 180);
		return () => clearTimeout(timer);
	}, [input]);
	useEffect(() => {
		function shortcut(e: KeyboardEvent) {
			if (
				(e.metaKey || e.ctrlKey) &&
				e.key.toLowerCase() === 'k' &&
				!document.querySelector('[role="dialog"]')
			) {
				e.preventDefault();
				show();
			}
		}
		window.addEventListener('keydown', shortcut);
		return () => window.removeEventListener('keydown', shortcut);
	}, []);
	const query = useInfiniteQuery({
		queryKey: ['conversation-search', ...assistantScope(), term],
		initialPageParam: 0,
		queryFn: ({ pageParam, signal }) =>
			client.get<{ items: Hit[]; more: boolean }>(
				'/workbench/conversations',
				{ q: term, offset: String(pageParam) },
				{ signal, silent: true },
			),
		getNextPageParam: (last, pages) => (last.more ? pages.length * 30 : undefined),
		enabled: open,
	});
	const mode = useGroupMode();
	const groupHits = useInfiniteQuery({
		queryKey: ['group-search', ...assistantScope(), term],
		initialPageParam: 0,
		queryFn: ({ pageParam, signal }) =>
			client.get<{ items: Hit[]; more: boolean }>(
				'/workbench/group-search',
				{ q: term, offset: String(pageParam) },
				{ signal, silent: true },
			),
		getNextPageParam: (last, pages) => (last.more ? pages.length * 30 : undefined),
		enabled: open && !!term && mode !== 'off',
	});
	const settled = input.trim() === term;
	const hits = settled
		? [
				...(query.data?.pages.flatMap((page) => page.items) ?? []),
				...(mode !== 'off' && term
					? (groupHits.data?.pages.flatMap((p) => p.items) ?? [])
					: []),
			]
		: [];
	function change(next: boolean) {
		setOpen(next);
		if (!next) {
			setInput('');
			setTerm('');
		}
	}
	function show() {
		trigger.current =
			document.activeElement instanceof HTMLElement ? document.activeElement : null;
		setOpen(true);
	}
	return (
		<ConversationSearchContext.Provider value={show}>
			{children}
			<Dialog open={open} onOpenChange={change}>
				<DialogContent
					aria-describedby={undefined}
					onCloseAutoFocus={(e) => {
						if (trigger.current?.isConnected) {
							e.preventDefault();
							trigger.current.focus();
						}
					}}
				>
					<DialogTitle>{t('people.search')}</DialogTitle>
					<input
						autoFocus
						type="search"
						aria-label={t('people.searchHint')}
						placeholder={t('people.searchHint')}
						maxLength={200}
						value={input}
						onChange={(e) => setInput(e.target.value)}
						onKeyDown={(e) => {
							if (e.nativeEvent.isComposing) return;
							const first = list.current?.querySelector('a');
							if (first && ['ArrowDown', 'Enter'].includes(e.key)) {
								e.preventDefault();
								if (e.key === 'Enter') first.click();
								else first.focus();
							}
						}}
						className="min-h-11 w-full rounded-lg border px-3"
					/>
					<div
						ref={list}
						className="max-h-[55dvh] overflow-y-auto"
						onKeyDown={(e) => {
							if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
							const links = Array.from(list.current?.querySelectorAll('a') ?? []);
							const at = links.indexOf(document.activeElement as HTMLAnchorElement);
							if (at >= 0) {
								e.preventDefault();
								links[
									Math.max(
										0,
										Math.min(
											links.length - 1,
											at + (e.key === 'ArrowDown' ? 1 : -1),
										),
									)
								].focus();
							}
						}}
					>
						{!input.trim() && (
							<h3 className="p-2 text-xs text-muted-foreground">
								{t('people.recent')}
							</h3>
						)}
						{hits.map((hit) => (
							<Link
								key={hit.id}
								to={
									hit.room
										? '/groups/' + hit.room + '?post=' + hit.id
										: '/chat/' + hit.agent_id + '/' + hit.id
								}
								onClick={() => change(false)}
								className="flex items-start gap-3 rounded-lg p-2.5 hover:bg-muted focus-visible:bg-muted"
							>
								<MessageSquare className="mt-1 size-4 shrink-0" />
								<span className="grid min-w-0">
									<strong className="truncate text-sm">
										{hit.title &&
										!/^\d{4}-\d\d-\d\d[ T]\d\d:\d\d/.test(hit.title)
											? hit.title
											: t('chat.session.unnamed')}
									</strong>
									<small className="truncate text-muted-foreground">
										{hit.room ? t('groups.title') : hit.agent_name}
										{hit.excerpt && ' · ' + hit.excerpt}
									</small>
								</span>
							</Link>
						))}
						{(!settled || query.isPending) && <p role="status">{t('desk.loading')}</p>}
						{query.isError && (
							<p role="alert">
								{t('people.searchError')}{' '}
								<button className="underline" onClick={() => void query.refetch()}>
									{t('desk.reload')}
								</button>
							</p>
						)}
						{settled && query.isSuccess && !hits.length && (
							<p role="status" className="p-2">
								{t('people.noChats')}
							</p>
						)}
						{!!term && mode !== 'off' && groupHits.hasNextPage && (
							<button
								disabled={groupHits.isFetchingNextPage}
								onClick={() => void groupHits.fetchNextPage()}
							>
								{t('groups.title')} · {t('desk.more')}
							</button>
						)}
						{query.hasNextPage && (
							<button
								disabled={query.isFetchingNextPage}
								onClick={() => void query.fetchNextPage()}
							>
								{t('desk.more')}
							</button>
						)}
					</div>
				</DialogContent>
			</Dialog>
		</ConversationSearchContext.Provider>
	);
}
