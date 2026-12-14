import { useInfiniteQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, Search, Settings2, Square, X } from 'lucide-react';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { toast } from 'sonner';

import { Topics, PostActions, ItemList } from './Collaboration';
import { Composer } from './Composer';
import {
	groupKey,
	useRoomItems,
	useCollaboration,
	requestId,
	errorLabel,
	roomPath,
	type Post,
	type Turn,
	type Page,
	type Group,
} from './data';
import { Operations, OperationsButton, RemoteReplies } from './Extensions';
import { FileLink } from './FileLink';
import { client } from '@/api/client';
import { BotAvatar } from '@/components/form/BotAvatar';
import { Button } from '@/components/ui/button';
import { useTranslation } from '@/i18n/useI18n';

function Reply({
	turn: r,
	g,
	latest,
	write,
	stop,
}: {
	turn: Turn;
	g: Group;
	latest: boolean;
	write: boolean;
	stop: (mid?: string) => void;
}) {
	const { t } = useTranslation();
	const [note, setNote] = useState('');
	const [busy, setBusy] = useState(false);
	const cache = useQueryClient();
	const member = g.members.find((m) => m.id === r.member_id);
	const running = ['queued', 'running', 'dispatching', 'waiting'].includes(r.state);
	async function act(kind: string, decision?: string) {
		setBusy(true);
		try {
			await client.post(
				'/workbench/turns/' + r.id + '/' + kind,
				{
					request_id: requestId(),
					version: r.version,
					action_id: r.action?.id,
					decision,
					note,
				},
				undefined,
				{ silent: true },
			);
		} catch (e) {
			toast.error(errorLabel(e));
		} finally {
			setBusy(false);
			void cache.invalidateQueries({ queryKey: groupKey() });
			void cache.invalidateQueries({ queryKey: ['groupActions'] });
		}
	}
	const asking = r.action?.kind === 'ask_group_user';
	return (
		<section className="flex items-start gap-3 py-3">
			<BotAvatar agent={r.agent_id} name={r.name} />
			<div className="min-w-0 flex-1 space-y-1">
				<div className="flex flex-wrap items-center gap-2">
					<strong className="font-medium">{r.name}</strong>
					<span
						className={
							running ? 'text-xs text-primary' : 'text-xs text-muted-foreground'
						}
					>
						{t('groups.' + r.state)}
						{r.origin && ' · ' + t('groups.op_' + r.origin, { defaultValue: r.origin })}
						{r.kind &&
							' · ' +
								t('groups.' + (r.kind === 'mention' ? 'mentionPeer' : r.kind)) +
								(r.parent_name ? ' ← ' + r.parent_name : '')}
						{r.decision === 'decline' && ' · ' + t('groups.declined')}
						{r.missing &&
							Object.keys(r.missing).length > 0 &&
							' · ' +
								t('groups.incomplete') +
								' ' +
								Object.keys(r.missing)
									.map((id) => g.members.find((m) => m.id === id)?.name)
									.join(' · ')}
						{!r.kind && r.attempt > 1 ? ' · #' + r.attempt : ''}
					</span>
					{running && member && (
						<button className="text-xs underline" onClick={() => stop(member.id)}>
							{t('groups.stopOne')}
						</button>
					)}
				</div>
				{r.text && (
					<p className="whitespace-pre-wrap leading-6 [overflow-wrap:anywhere]">
						{r.text}
					</p>
				)}
				{r.delivery && <FileLink rid={g.id} file={r.delivery} operation={r.id} />}
				{r.error && (
					<p className="text-sm text-destructive">
						{t('groups.' + r.error, { defaultValue: r.error })}
					</p>
				)}
				{r.state === 'failed' && write && latest && member && (
					<Button
						size="sm"
						variant="outline"
						disabled={busy}
						onClick={() => void act('retry')}
					>
						{t('groups.retry')}
					</Button>
				)}
				{r.state === 'reconciling' && (
					<div className="grid gap-2 rounded-xl border p-3">
						<p>{t('groups.checkReceipt')}</p>
						<input
							className="rounded border p-2"
							placeholder={t('groups.evidence')}
							value={note}
							onChange={(e) => setNote(e.target.value)}
						/>
						<div className="flex flex-wrap gap-2">
							{['stopped', 'failed'].map((s) => (
								<Button
									variant="outline"
									key={s}
									size="sm"
									disabled={busy || !note.trim()}
									onClick={() => void act('resolve', s)}
								>
									{t('groups.mark')} {t('groups.' + s)}
								</Button>
							))}
						</div>
					</div>
				)}
				{r.action && write && (
					<div className="grid gap-3 rounded-xl border bg-background p-4">
						<p className="font-medium">
							{t(asking ? 'groups.question' : 'groups.approveNote')}
						</p>
						<p className="max-h-52 overflow-auto whitespace-pre-wrap [overflow-wrap:anywhere]">
							{r.action.text}
						</p>
						{asking && (
							<textarea
								className="rounded-lg border p-2"
								aria-label={t('groups.reply')}
								value={note}
								onChange={(e) => setNote(e.target.value)}
							/>
						)}
						<div className="flex gap-2">
							<Button
								size="sm"
								disabled={busy || (asking && !note.trim())}
								onClick={() => void act('answer', asking ? 'reply' : 'allow')}
							>
								{t(asking ? 'groups.reply' : 'groups.allow')}
							</Button>
							<Button
								variant="outline"
								size="sm"
								disabled={busy}
								onClick={() => void act('answer', 'deny')}
							>
								{t('groups.deny')}
							</Button>
						</div>
					</div>
				)}
				<details className="text-xs text-muted-foreground">
					<summary className="w-fit cursor-pointer">{t('groups.details')}</summary>
					<p className="break-all">
						{r.id}{' '}
						{r.usage && ' · ' + r.usage.input + ' / ' + r.usage.output + ' tokens'}
					</p>
				</details>
			</div>
		</section>
	);
}
function useEvents(rid: string, start?: number) {
	const cache = useQueryClient();
	const first = useRef<number | undefined>(undefined);
	const ready = start !== undefined;
	useEffect(() => {
		if (!ready) return;
		const abort = new AbortController();
		let timer: ReturnType<typeof setTimeout>;
		let cursor = first.current ?? 0;
		async function connect() {
			try {
				const res = await client.stream(roomPath(rid) + '/events', {
					params: { after: String(cursor) },
					signal: abort.signal,
					silent: true,
				});
				const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();
				let buffer = '';
				while (!abort.signal.aborted) {
					const { value, done } = await reader.read();
					if (done) break;
					const frames = (buffer + value).split('\n\n');
					buffer = frames.pop() ?? '';
					let changed = false;
					for (const frame of frames) {
						const id = Number(/^id: (\d+)/m.exec(frame)?.[1]);
						if (id > cursor) {
							cursor = id;
							changed = true;
						}
					}
					if (changed) {
						void cache.invalidateQueries({
							queryKey: groupKey(),
						} as const);
						void cache.invalidateQueries({ queryKey: ['groupActions'] });
					}
				}
			} catch {
				/* A new connection resumes after the last complete frame. */
			}
			if (!abort.signal.aborted) timer = setTimeout(connect, 2000);
		}
		void connect();
		return () => {
			abort.abort();
			clearTimeout(timer);
		};
	}, [cache, rid, ready]);
	useLayoutEffect(() => {
		if (start !== undefined && first.current === undefined) first.current = start;
	}, [start]);
}
export function Timeline({
	rid,
	edit,
	writable,
}: {
	rid: string;
	edit: (g: Group) => void;
	writable: boolean;
}) {
	const { t } = useTranslation();
	const [params, setParams] = useSearchParams();
	const focus = params.get('post') ?? '';
	const [search, setSearch] = useState('');
	const [showSearch, setShowSearch] = useState(false);
	const path = roomPath(rid);
	const items = useRoomItems(rid);
	const features = useCollaboration();
	const [panel, setPanel] = useState<Post | true | null>(null);
	const ext = features?.extensions;
	const enabled =
		ext && (ext.sharing || ext.automations || ext.connectors.length > 0 || ext.remote);
	const cache = useQueryClient();
	const scroll = useRef<HTMLDivElement>(null);
	const pinned = useRef(true);
	const restore = useRef(0);
	const pages = useInfiniteQuery({
		queryKey: [...groupKey(), rid, search, focus],
		initialPageParam: 0,
		queryFn: ({ pageParam, signal }) =>
			client.get<Page>(
				path + '/posts',
				{
					q: search,
					...(focus ? { post_id: focus } : {}),
					...(pageParam ? { before_seq: String(pageParam) } : {}),
				},
				{ signal, silent: true },
			),
		getNextPageParam: (last) => (last.more ? last.items[0]?.seq : undefined),
		refetchInterval: (query) =>
			query.state.data?.pages.some((p) =>
				p.items.some((i) => i.turns.some((r) => r.state === 'running')),
			)
				? 700
				: 15000,
	});
	const g = pages.data?.pages[0]?.group;
	useEvents(rid, g?.water);
	const list =
		pages.data?.pages
			.slice()
			.reverse()
			.flatMap((p) => p.items) ?? [];
	useLayoutEffect(() => {
		const box = scroll.current;
		if (!box) return;
		if (restore.current && !pages.isFetchingNextPage) {
			box.scrollTop += box.scrollHeight - restore.current;
			restore.current = 0;
		} else if (pinned.current && !search) box.scrollTop = box.scrollHeight;
	}, [pages.data, pages.isFetchingNextPage, search]);
	useEffect(() => {
		if (!g?.unread || focus || search || document.hidden || !pinned.current) return;
		const through = g.water;
		let disposed = false;
		let timer: ReturnType<typeof setTimeout> | undefined;
		async function markRead(retry = true) {
			if (disposed || document.hidden || !pinned.current || !navigator.onLine) return;
			try {
				await client.post(path + '/read', { through }, undefined, { silent: true });
				await cache.invalidateQueries({ queryKey: groupKey(), exact: true });
			} catch {
				// A failed acknowledgement leaves the server's unread watermark intact.
				if (!disposed && retry) timer = setTimeout(() => void markRead(false), 2000);
			}
		}
		const reconnect = () => void markRead();
		window.addEventListener('online', reconnect);
		void markRead();
		return () => {
			disposed = true;
			clearTimeout(timer);
			window.removeEventListener('online', reconnect);
		};
	}, [g, focus, search, path, cache]);
	if (!g)
		return (
			<p className="p-6">
				{pages.error ? errorLabel(pages.error) : t('desk.loading')}{' '}
				<Link to="/groups" className="underline">
					{t('groups.title')}
				</Link>
			</p>
		);
	const write = writable && !g.archived;
	async function stop(member_id?: string) {
		if (!g) return;
		try {
			await client.post(
				path + '/stop',
				{ request_id: requestId(), group_revision: g.revision, member_id },
				undefined,
				{ silent: true },
			);
		} catch (e) {
			toast.error(errorLabel(e));
		} finally {
			void cache.invalidateQueries({ queryKey: groupKey() });
		}
	}
	return (
		<div className="flex h-full min-w-0 flex-1 flex-col text-sm">
			<header className="flex items-center gap-1 border-b p-3 sm:px-5">
				<Link to="/groups" className="p-1 md:hidden" aria-label={t('groups.title')}>
					<ArrowLeft size={18} />
				</Link>
				<button
					className="min-w-0 flex-1 text-left"
					disabled={!writable || !!g.parent}
					onClick={() => edit(g)}
				>
					<h1 className="truncate text-base font-semibold">
						{g.name || t('groups.untitled')}
					</h1>
					<p className="truncate text-xs text-muted-foreground">
						{g.members.length} {t('groups.members')} · {t('groups.' + g.mode)}
					</p>
				</button>
				<Button
					size="icon"
					variant="ghost"
					aria-label={t('groups.search')}
					onClick={() => {
						setShowSearch(!showSearch);
						setSearch('');
						setParams({});
					}}
				>
					<Search />
				</Button>
				{!g.archived && (
					<Button
						variant="ghost"
						size="icon"
						title={t('groups.stop')}
						aria-label={t('groups.stop')}
						onClick={() => void stop()}
					>
						<Square />
					</Button>
				)}
				{enabled && <OperationsButton open={() => setPanel(true)} />}
				{panel && (
					<Operations
						g={g}
						source={panel === true ? undefined : panel}
						close={() => setPanel(null)}
					/>
				)}
				{features?.collaboration && <Topics g={g} writable={writable} />}
				{writable && !g.parent && (
					<Button
						size="icon"
						variant="ghost"
						aria-label={t('groups.configure')}
						onClick={() => edit(g)}
					>
						<Settings2 />
					</Button>
				)}
			</header>
			{showSearch && (
				<input
					autoFocus
					className="mx-4 mt-2 rounded-lg border p-2"
					placeholder={t('groups.search')}
					value={search}
					onChange={(e) => setSearch(e.target.value)}
				/>
			)}
			{focus && (
				<Button variant="ghost" onClick={() => setParams({})}>
					<X />
					{t('groups.back')}
				</Button>
			)}
			<div
				ref={scroll}
				onScroll={(e) => {
					const el = e.currentTarget;
					pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
				}}
				className="min-h-0 flex-1 overflow-y-auto [overflow-anchor:none]"
			>
				<div className="mx-auto max-w-4xl px-4 py-5 sm:px-8">
					{pages.hasNextPage && (
						<Button
							variant="ghost"
							disabled={pages.isFetchingNextPage}
							onClick={() => {
								restore.current = scroll.current?.scrollHeight ?? 0;
								pinned.current = false;
								void pages.fetchNextPage();
							}}
						>
							{t('groups.older')}
						</Button>
					)}
					{!list.length && (
						<div className="mx-auto mt-[12vh] max-w-md text-center">
							<div className="mb-4 flex justify-center -space-x-1">
								{g.members.slice(0, 8).map((m) => (
									<BotAvatar key={m.id} agent={m.agent_id} name={m.name} />
								))}
							</div>
							<h2 className="text-xl font-medium">
								{search || focus ? t('groups.noResults') : g.name}
							</h2>
							<p className="mt-2 whitespace-pre-wrap text-muted-foreground">
								{search || focus ? '' : g.description || t('groups.start')}
							</p>
						</div>
					)}
					{list.map((p) => (
						<article key={p.id} className="mb-7">
							<div className="mb-2 flex items-center justify-between text-xs text-muted-foreground">
								<span>{new Date(p.created * 1000).toLocaleString()}</span>
								{enabled && (
									<button className="hover:underline" onClick={() => setPanel(p)}>
										{t('groups.postOps')}
									</button>
								)}
								<Link
									to={'/groups/' + rid + '?post=' + p.id}
									className="hover:underline"
								>
									#{p.seq}
								</Link>
							</div>
							<div className="ml-auto w-fit max-w-[94%] rounded-2xl rounded-tr-sm bg-muted px-4 py-3">
								<p className="whitespace-pre-wrap leading-6 [overflow-wrap:anywhere]">
									{p.text}
								</p>
								{p.assets.map((f) => (
									<FileLink key={f.id} rid={rid} file={f} />
								))}
							</div>
							{!p.turns.length && (
								<p className="mt-2 text-right text-xs text-muted-foreground">
									{t('groups.recordOnly')}
								</p>
							)}
							{p.turns.map((r) => (
								<Reply
									key={r.id}
									turn={r}
									g={g}
									latest={
										!p.turns.some(
											(other) =>
												other.agent_id === r.agent_id &&
												other.attempt > r.attempt,
										)
									}
									write={write}
									stop={stop}
								/>
							))}
							{!!p.remote?.length && (
								<RemoteReplies
									p={p}
									write={write && !!ext?.remote && !!ext.admin}
								/>
							)}
							{features?.collaboration && write && <PostActions g={g} p={p} />}
							{items.some((i) => i.post === p.id) && (
								<ItemList
									files={p.assets}
									group={g}
									post={p.id}
									items={items}
									write={write}
								/>
							)}
						</article>
					))}
				</div>
			</div>
			{write ? (
				<Composer
					group={g}
					onSent={() => {
						setParams({});
						setSearch('');
						setShowSearch(false);
						pinned.current = true;
					}}
				/>
			) : (
				<p className="p-5 text-center">
					{t(g.archived ? 'groups.archived' : 'groups.groups_readonly')}
				</p>
			)}
		</div>
	);
}
