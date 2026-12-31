import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Hash, Plus, Settings2 } from 'lucide-react';
import { useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { toast } from 'sonner';

import {
	useCollaboration,
	useGroups,
	errorLabel,
	groupKey,
	groups,
	requestId,
	roomPath,
	type Group,
	type Post,
} from './data';
import type { Asset } from './data';
import { FileLink } from './FileLink';
import { RoomDecisions } from './RoomDecisions';
import { client } from '@/api/client';
import { runApi } from '@/api/runs';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { useTranslation } from '@/i18n/useI18n';

const nowSeconds = () => Date.now() / 1000;
const control = 'min-w-0 w-full border rounded-lg bg-background p-2 text-sm';
export function Topics({ g, writable }: { g: Group; writable: boolean }) {
	const { t } = useTranslation();
	const cache = useQueryClient();
	const navigate = useNavigate();
	const [open, setOpen] = useState(false);
	const [name, setName] = useState('');
	const [closed, setClosed] = useState(false);
	const [busy, setBusy] = useState(false);
	const id = useRef('');
	async function save() {
		setBusy(true);
		try {
			const body = { name, closed, revision: g.revision, request_id: id.current };
			const result = g.parent
				? await client.patch<Group>(roomPath(g.id), body)
				: await client.post<Group>(groups + '/' + g.id + '/rooms', body);
			setOpen(false);
			await cache.invalidateQueries({ queryKey: groupKey() });
			navigate('/groups/' + result.id);
		} catch (e) {
			toast.error(errorLabel(e));
		} finally {
			setBusy(false);
		}
	}
	const title = t(g.parent ? 'groups.editTopic' : 'groups.addTopic');
	return (
		<>
			{g.parent && (
				<Link className="shrink-0 text-xs underline" to={'/groups/' + g.parent}>
					{t('groups.parent')}
				</Link>
			)}
			{writable && (g.parent || !g.archived) && (
				<Button
					aria-label={title}
					title={title}
					size="icon"
					variant="ghost"
					onClick={() => {
						id.current = requestId();
						setName(g.parent ? g.name : '');
						setClosed(!!g.closed);
						setOpen(true);
					}}
				>
					{g.parent ? <Settings2 /> : <Hash />}
				</Button>
			)}
			<Dialog open={open} onOpenChange={setOpen}>
				<DialogContent aria-describedby={undefined}>
					<DialogTitle>{title}</DialogTitle>
					<input
						className={control}
						maxLength={100}
						aria-label={t('groups.topicName')}
						placeholder={t('groups.topicName')}
						value={name}
						onChange={(e) => setName(e.target.value)}
					/>
					{g.parent && (
						<label>
							<input
								type="checkbox"
								checked={closed}
								onChange={(e) => setClosed(e.target.checked)}
							/>{' '}
							{t('groups.closeTopic')}
						</label>
					)}
					<Button disabled={busy} onClick={() => void save()}>
						{t('groups.save')}
					</Button>
				</DialogContent>
			</Dialog>
		</>
	);
}

type FileInspection = {
	fingerprint: string;
	size: number;
	protected_bytes: number;
	changes: Record<
		string,
		{
			index: string;
			work: string;
			index_from?: string;
			work_from?: string;
			binary: boolean;
			size: number;
			mode?: string;
			index_mode?: string;
		}
	>;
};

function BaselineSelection() {
	const { t } = useTranslation();
	const [mode, setMode] = useState('none');
	const [files, setFiles] = useState('');
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState('');
	const [saved, setSaved] = useState<{ id: string; size: number }>();
	const [inspection, setInspection] = useState<FileInspection>();
	const root = '/workbench/project-snapshots';
	const preview = useQuery({
		queryKey: [...groupKey(), 'snapshot-preview'],
		enabled: mode === 'files',
		queryFn: () =>
			client.get<{
				head: string;
				files: number;
				bytes: number;
				excess: number;
				untracked: number;
				staged: number;
			}>(root + '/preview'),
	});
	const info = preview.data;
	const names = files
		.split('\n')
		.map((s) => s.trim())
		.filter(Boolean);
	async function protect() {
		if (!info || !names.length) return;
		setBusy(true);
		setError('');
		try {
			if (!inspection) {
				setInspection(
					await client.post<FileInspection>(root + '/inspect', {
						head: info.head,
						names,
						request_id: requestId(),
					}),
				);
				return;
			}
			const result = await client.post<{ id: string; size: number }>(root, {
				fingerprint: inspection.fingerprint,
				head: info.head,
				names,
				request_id: requestId(),
			});
			setSaved(result);
		} catch (e) {
			setSaved(undefined);
			setInspection(undefined);
			setError(errorLabel(e));
			void preview.refetch();
		} finally {
			setBusy(false);
		}
	}
	return (
		<fieldset className="grid min-w-0 gap-2 rounded-lg border p-3">
			<legend>{t('delegation.materials')}</legend>
			<select
				className={control}
				disabled={busy}
				value={mode}
				aria-label={t('delegation.materials')}
				onChange={(e) => {
					setMode(e.target.value);
					setSaved(undefined);
					setInspection(undefined);
					setError('');
				}}
			>
				<option value="none">{t('delegation.noFiles')}</option>
				<option value="head">{t('groups.snapshot')}</option>
				<option value="files">{t('delegation.selection')}</option>
			</select>
			{mode === 'head' && <input type="hidden" name="code" value="true" />}
			{mode === 'files' && (
				<>
					{info && (
						<p className="text-xs text-muted-foreground">
							HEAD {info.head.slice(0, 10)} · {t('delegation.inventory', info)}
						</p>
					)}
					{info && info.excess > 0 && (
						<p>{t('delegation.excess', { size: info.excess })}</p>
					)}
					<label>
						{t('delegation.grant')}
						<input
							type="number"
							className={control}
							name="minutes"
							min={1}
							max={1440}
							required
							defaultValue="60"
						/>
					</label>
					<label>
						{t('delegation.paths')}
						<textarea
							className={control}
							required
							value={files}
							disabled={busy}
							onChange={(e) => {
								setFiles(e.target.value);
								setSaved(undefined);
								setInspection(undefined);
								setError('');
							}}
						/>
					</label>
					<Button
						type="button"
						disabled={!info || !names.length || busy}
						variant="outline"
						onClick={() => void protect()}
					>
						{inspection ? t('delegation.protect') : t('delegation.inspect')}
					</Button>
					{inspection && (
						<div className="space-y-1 text-xs">
							<p>
								{t('delegation.bytes', {
									work: inspection.size,
									total: inspection.protected_bytes,
								})}
							</p>
							<ul className="max-h-40 space-y-1 overflow-y-auto break-all">
								{Object.entries(inspection.changes).map(([name, item]) => (
									<li key={name}>
										<strong>{name}</strong> · {item.size} B{' '}
										{item.binary && t('delegation.binary')}
										<div>
											{t('delegation.index')} ·{' '}
											{t('delegation.' + item.index)} {item.index_mode}{' '}
											{item.index_from && '← ' + item.index_from}
										</div>
										<div>
											{t('delegation.tree')} · {t('delegation.' + item.work)}{' '}
											{item.mode} {item.work_from && '← ' + item.work_from}
										</div>
									</li>
								))}
							</ul>
						</div>
					)}
					{(preview.error || error) && (
						<p role="alert">{error || errorLabel(preview.error)}</p>
					)}
					<label className="text-xs">
						{t('delegation.selected')}
						<input
							className={control}
							readOnly
							name="baseline"
							value={saved?.id ?? ''}
						/>
					</label>
					{saved && (
						<p>
							{names.length} · {saved.size} B
						</p>
					)}
				</>
			)}
		</fieldset>
	);
}

export function PostActions({ g, p }: { g: Group; p: Post }) {
	const { t } = useTranslation();
	const cache = useQueryClient();
	const [action, setAction] = useState('');
	const [mid, setMid] = useState(g.members.find((m) => !m.paused)?.id ?? '');
	const [busy, setBusy] = useState(false);
	const [err, setErr] = useState('');
	const attempt = useRef({ key: '', id: '' });
	const features = useCollaboration();
	const summary = action === 'summary';
	const [proposal, setProposal] = useState<Post['turns'][number]>();
	async function run(action: string, data: Record<string, unknown>) {
		setBusy(true);
		setErr('');
		const key = JSON.stringify([action, data, g.revision]);
		if (attempt.current.key !== key) attempt.current = { key, id: requestId() };
		try {
			await client.post(
				'/workbench/posts/' + p.id + '/' + action,
				{ ...data, revision: g.revision, request_id: attempt.current.id },
				undefined,
				{ silent: true },
			);
			setAction('');
			attempt.current.key = '';
			await cache.invalidateQueries({ queryKey: groupKey() });
		} catch (e) {
			setErr(errorLabel(e));
		} finally {
			setBusy(false);
		}
	}
	return (
		<div className="mt-2 flex flex-wrap items-center justify-end gap-x-4 gap-y-1 text-xs text-muted-foreground">
			{features?.multi_bot?.knowledge && <RoomDecisions group={g} post={p} />}
			{p.budget?.enabled && (
				<span>
					{t('groups.relay')} {p.budget.used}/{p.budget.max_steps} · {p.budget.tokens} +{' '}
					{p.budget.reserved ?? 0} {t('groups.reserved')} / {p.budget.cap} tokens
				</span>
			)}
			{p.summaries
				?.filter((s) => s.state !== 'submitted')
				.map((s) => (
					<span key={s.id}>
						{t('groups.summary')} · {t('groups.' + s.state)}{' '}
						{s.responded != null && (
							<>
								{s.responded} {t('delegation.responses')} · {s.accepted}{' '}
								{t('delegation.accepted')} ·{' '}
							</>
						)}
						{Object.keys(s.missing ?? {})
							.map((id) =>
								[
									g.members.find((m) => m.id === id)?.name,
									t('delegation.' + s.missing?.[id], {
										defaultValue: s.missing?.[id] ?? '',
									}),
								].join(' '),
							)
							.join(' · ')}
					</span>
				))}
			{p.turns
				.filter((r) => r.blocked === 'relay_limit' && !p.budget?.closed)
				.map((r) => (
					<button
						key={r.id}
						disabled={busy}
						onClick={() => void run('continue', { operation_id: r.id, extra: 2 })}
						className="underline"
					>
						{r.name} · {t('groups.continueRelay')}
					</button>
				))}
			{!!p.turns.length && (
				<button
					className="hover:text-foreground"
					onClick={() => {
						setAction('summary');
						setErr('');
						setMid(g.members.find((m) => !m.paused)?.id ?? '');
					}}
				>
					{t('groups.summary')}
				</button>
			)}
			{features?.assignments &&
				p.turns
					.filter((r) => r.proposal === 'pending')
					.map((r) => (
						<div key={r.id} className="flex flex-wrap gap-3">
							<button
								disabled={busy}
								onClick={() => {
									setProposal(r);
									setMid(r.member_id);
									setAction('assign');
									setErr('');
								}}
							>
								{t('delegation.proposal')} · {r.name}
							</button>
							<button
								disabled={busy}
								onClick={() =>
									void run('proposals/' + r.id + '/decline', {
										version: r.version,
									})
								}
							>
								{t('delegation.dismiss')}
							</button>
						</div>
					))}
			{features?.assignments && (
				<button
					className="inline-flex items-center gap-1 hover:text-foreground"
					onClick={() => {
						setProposal(undefined);
						setAction('assign');
						setErr('');
					}}
				>
					<Plus size={13} />
					{t('groups.assign')}
				</button>
			)}
			{!action && err && <span role="alert">{err}</span>}
			<Dialog
				open={!!action}
				onOpenChange={(o) => {
					if (!o) setAction('');
				}}
			>
				<DialogContent
					aria-describedby={undefined}
					className="max-h-[90dvh] overflow-y-auto"
				>
					<DialogTitle>{t('groups.' + (action || 'assign'))}</DialogTitle>
					<form
						className="grid gap-3 text-sm"
						onSubmit={(e) => {
							e.preventDefault();
							const f = new FormData(e.currentTarget);
							if (f.has('baseline') && f.get('skill')) {
								setErr(t('delegation.noSkill'));
								return;
							}
							if (f.has('baseline') && !f.get('baseline')) {
								setErr(t('delegation.needProtection'));
								return;
							}
							void run(
								action,
								summary
									? {
											member_id: mid,
											required: f.getAll('required'),
											wait_seconds: Number(f.get('wait')),
											allow_missing: f.has('partial'),
										}
									: {
											member_id: mid || null,
											proposal_id: proposal?.id,
											proposal_version: proposal?.version,
											goal: f.get('goal'),
											acceptance: f.get('criteria'),
											skill: f.get('skill'),
											code: f.has('code'),
											baseline: f.get('baseline') || undefined,
											read_seconds: f.has('baseline')
												? Number(f.get('minutes')) * 60
												: undefined,
											files: f.getAll('file'),
											share_text: f.has('text'),
											replies: f.getAll('reply'),
										},
							);
						}}
					>
						<label>
							{t('groups.responsible')}
							<select
								className={control}
								value={mid}
								disabled={!summary && !!proposal}
								onChange={(e) => setMid(e.target.value)}
							>
								{!summary && <option value="">{t('groups.human')}</option>}
								{g.members.map((m) => (
									<option disabled={m.paused} key={m.id} value={m.id}>
										{m.name} · {m.model?.model} ·{' '}
										{t('collab.' + (m.model_source ?? 'member'))}
									</option>
								))}
							</select>
						</label>
						{summary ? (
							<>
								<fieldset>
									<legend>{t('groups.required')}</legend>
									{g.members.map((m) => (
										<label key={m.id} className="mr-3">
											<input
												type="checkbox"
												name="required"
												value={m.id}
												defaultChecked={p.turns.some(
													(r) =>
														r.member_id === m.id &&
														r.kind !== 'summary',
												)}
											/>{' '}
											{m.name}
										</label>
									))}
								</fieldset>
								<label>
									{t('groups.waitSeconds')}
									<input
										className={control}
										type="number"
										min={0}
										max={86400}
										name="wait"
										defaultValue={60}
									/>
								</label>
								<label>
									<input type="checkbox" name="partial" />{' '}
									{t('groups.allowMissing')}
								</label>
							</>
						) : (
							<>
								<label>
									{t('groups.goal')}
									<textarea
										className={control}
										name="goal"
										defaultValue={proposal?.text}
										required
										maxLength={8000}
									/>
								</label>
								<label>
									{t('groups.criteria')}
									<input className={control} name="criteria" maxLength={2000} />
								</label>
								<label>
									{t('groups.skill')}
									<input
										className={control}
										name="skill"
										placeholder="project-brief"
										pattern="[a-zA-Z0-9_\-]*"
									/>
								</label>
								{features?.multi_bot?.snapshots && mid ? (
									<BaselineSelection />
								) : (
									features?.code && (
										<label>
											<input type="checkbox" name="code" />{' '}
											{t('groups.snapshot')}
										</label>
									)
								)}
								<fieldset className="grid min-w-0 gap-2 rounded-lg border p-3">
									<legend>{t('groups.share')}</legend>
									<label className="truncate">
										<input type="checkbox" name="text" /> {p.text}
									</label>
									{p.assets.map((f) => (
										<label key={f.id}>
											<input type="checkbox" name="file" value={f.id} />{' '}
											{f.name}
										</label>
									))}
									{p.turns
										.filter((r) => r.state === 'completed')
										.map((r) => (
											<label key={r.id} className="truncate">
												<input type="checkbox" name="reply" value={r.id} />{' '}
												{r.name} · {r.text.slice(0, 100)}
											</label>
										))}
								</fieldset>
								<p className="text-xs text-muted-foreground">
									{t('groups.privateRun')} {t('delegation.private')}
								</p>
							</>
						)}
						{err && (
							<p role="alert" className="text-destructive">
								{err}
							</p>
						)}
						<Button disabled={busy || (summary && !mid)}>
							{t('groups.' + (action || 'assign'))}
						</Button>
					</form>
				</DialogContent>
			</Dialog>
		</div>
	);
}

export type Item = {
	id: string;
	room: string;
	post: string;
	goal: string;
	acceptance: string;
	agent: string | null;
	session: string;
	status: string;
	shared: string;
	files: string[];
	skill?: string;
	commit?: string;
	version: number;
	run: string | null;
	run_version: number;
	reason?: string;
	error?: string;
	updated: number;
	unread: boolean;
	revisable: boolean;
	until?: number;
	comments: { text: string; at: number; attachments?: Asset[] }[];
	publications: {
		summary: string;
		run: string;
		digest: string;
		files?: Record<string, string>;
	}[];
	history: { session: string; run: string; agent: string }[];
};
function SourceFilter({
	items,
	value,
	set,
	showBots,
}: {
	items: Item[];
	value: string;
	set: (s: string) => void;
	showBots: boolean;
}) {
	const { t } = useTranslation();
	const { data: rooms = [] } = useGroups();
	const members = new Map(
		rooms.flatMap((g) => g.members.map((m) => [m.agent_id, m.name] as const)),
	);
	const names = new Map(rooms.map((g) => [g.id, g.name || t('groups.untitled')]));
	const owners = Array.from(new Set(items.map((i) => i.agent)));
	const sources = Array.from(new Set(items.map((i) => i.room)));
	return (
		<select
			className="max-w-full rounded border p-1 text-sm"
			aria-label={t('groups.allSources')}
			value={value}
			onChange={(e) => set(e.target.value)}
		>
			<option value="">{t('groups.allSources')}</option>
			{showBots &&
				owners.map((id) => (
					<option key={id || 'human'} value={'agent-' + id}>
						{id ? (members.get(id) ?? id) : t('groups.human')}
					</option>
				))}
			{sources.map((id) => {
				const g = rooms.find((g) => g.id === id);
				return (
					<option key={id} value={'room-' + id}>
						{g?.parent && names.get(g.parent) + ' / '}
						{names.get(id) ?? id} · {id.slice(0, 5)}
					</option>
				);
			})}
		</select>
	);
}
export function ItemList({
	group,
	agent,
	post,
	items,
	files = [],
	write,
}: {
	group?: Group;
	agent?: string;
	post?: string;
	items?: Item[];
	files?: Asset[];
	write: boolean;
}) {
	const { t } = useTranslation();
	const filterKey = JSON.stringify([...groupKey(), 'work-filter', agent]);
	const [filter, setFilter] = useState(() =>
		post ? 'all' : (sessionStorage.getItem(filterKey) ?? 'all'),
	);
	const [query, setQuery] = useState('');
	const [source, setSource] = useState(() =>
		post ? '' : (sessionStorage.getItem(filterKey + '-source') ?? ''),
	);
	const all = useQuery({
		queryKey: [...groupKey(), 'items', agent],
		enabled: !items,
		queryFn: () => client.get<Item[]>('/workbench/items', agent ? { agent } : {}),
		refetchInterval: 5000,
	});
	const list = (items ?? all.data ?? []).filter(
		(i) =>
			(!post || i.post === post) &&
			(!source || source === 'agent-' + i.agent || source === 'room-' + i.room) &&
			i.goal.toLowerCase().includes(query.toLowerCase()) &&
			(filter === 'all' ||
				filter === i.status ||
				(filter === 'unread' && i.unread) ||
				(filter === 'stale' && nowSeconds() - i.updated > 86400) ||
				(filter === 'delivered' && i.publications.length > 0)),
	);
	if (!post && !all.data?.length) return null;
	return (
		<div className="grid min-w-0 gap-2">
			{!post && (
				<div className="flex flex-wrap items-center gap-2">
					<h2 className="mr-auto font-medium">{t('groups.items')}</h2>
					<SourceFilter
						items={all.data ?? []}
						showBots={!agent}
						value={source}
						set={(s) => {
							setSource(s);
							sessionStorage.setItem(filterKey + '-source', s);
						}}
					/>
					<input
						className="rounded border px-2 py-1 text-sm"
						placeholder={t('groups.filter')}
						value={query}
						onChange={(e) => setQuery(e.target.value)}
					/>
					<select
						className="rounded border p-1 text-sm"
						aria-label={t('groups.filter')}
						value={filter}
						onChange={(e) => {
							setFilter(e.target.value);
							sessionStorage.setItem(filterKey, e.target.value);
						}}
					>
						{Array.from(
							new Set([
								'all',
								'unread',
								'stale',
								'delivered',
								filter,
								...(all.data ?? []).map((i) => i.status),
							]),
						).map((state) => (
							<option key={state} value={state}>
								{t('groups.' + (state === 'all' ? 'allItems' : state), {
									defaultValue: state,
								})}
							</option>
						))}
					</select>
				</div>
			)}
			{list.map((i) => (
				<ItemCard files={files} key={i.id} item={i} group={group} write={write} />
			))}
		</div>
	);
}
function ItemCard({
	files,
	item: i,
	group,
	write,
}: {
	files: Asset[];
	item: Item;
	group?: Group;
	write: boolean;
}) {
	const { t } = useTranslation();
	const cache = useQueryClient();
	const [busy, setBusy] = useState(false);
	const [note, setNote] = useState('');
	const [mid, setMid] = useState('');
	const [attached, setAttached] = useState<string[]>([]);
	const assignments = useCollaboration()?.assignments;
	const terminal = ['failed', 'succeeded', 'canceled'].includes(i.status);
	const active =
		!!i.run && !terminal && !['closed', 'later', 'waiting', 'human'].includes(i.status);
	async function change(action: string) {
		setBusy(true);
		try {
			if (action === 'supplement' && active) {
				await client.post('/assistant/messages', {
					request_id: requestId(),
					reply_to: i.run,
					session_id: i.session,
					agent_id: i.agent,
					text: note,
				});
			} else if (action === 'cancel' && active) {
				await client.post('/runs/' + i.run + '/cancel', {
					version: i.run_version,
					request_id: requestId(),
				});
			} else
				await client.patch('/workbench/items/' + i.id, {
					action,
					attachments: action === 'comment' ? attached : [],
					version: i.version,
					request_id: requestId(),
					note,
					member_id: mid || null,
					run_id: i.run,
					until: nowSeconds() + 3600,
				});
			setNote('');
			setAttached([]);
			await cache.invalidateQueries({ queryKey: groupKey() });
		} catch (e) {
			toast.error(errorLabel(e));
		} finally {
			setBusy(false);
		}
	}
	return (
		<details className="min-w-0 rounded-xl border bg-card px-3 py-2 text-sm">
			<summary className="cursor-pointer break-words">
				{i.unread && <span className="mr-2 text-primary">●</span>}
				{i.goal} ·{' '}
				<span className="text-muted-foreground">
					{t('groups.' + i.status, { defaultValue: i.status })}
				</span>
			</summary>
			<div className="mt-3 grid gap-2 [overflow-wrap:anywhere]">
				{i.acceptance && (
					<p>
						{t('groups.criteria')} · {i.acceptance}
					</p>
				)}
				{i.error && <p role="alert">{t('groups.' + i.error, { defaultValue: i.error })}</p>}
				{i.commit && <code className="text-xs">source · {i.commit}</code>}
				{(i.shared || i.files.length > 0 || i.skill) && (
					<details>
						<summary className="cursor-pointer">
							{t('groups.materials', { count: i.files.length })}
						</summary>
						{i.skill && <code>{i.skill}</code>}
						<p className="whitespace-pre-wrap">{i.shared}</p>
					</details>
				)}
				{i.reason && <p>{i.reason}</p>}
				{i.status === 'later' && i.until && (
					<time>{new Date(i.until * 1000).toLocaleString()}</time>
				)}
				<div className="flex flex-wrap gap-3 text-xs">
					{!group && (
						<Link className="underline" to={'/groups/' + i.room + '?post=' + i.post}>
							{t('groups.source')}
						</Link>
					)}
					{i.history.map((h, n) => (
						<Link
							key={h.run}
							className="underline"
							to={'/chat/' + h.agent + '/' + h.session + '#' + h.run}
						>
							{t('groups.execute')} · v{n + 1}
						</Link>
					))}
				</div>
				{i.comments.map((c, n) => (
					<div key={n}>
						{t('groups.comment')} · {c.text}
						{c.attachments?.map((a) => (
							<FileLink key={a.id} rid={i.room} file={a} />
						))}
					</div>
				))}
				{i.publications.map((p) => (
					<p className="rounded-lg bg-muted p-2" key={p.run} title={p.digest}>
						{t('groups.delivered')} · {p.summary}
						{Object.entries(p.files ?? {}).map(([name, sha]) => (
							<button
								key={name}
								title={sha}
								className="block underline text-xs"
								onClick={() =>
									void runApi
										.download(p.run, name)
										.catch((e) => toast.error(errorLabel(e)))
								}
							>
								{name} · SHA256 {sha.slice(0, 12)}
							</button>
						))}
					</p>
				))}
				{write && (
					<>
						{files.length > 0 && (
							<details>
								<summary>{t('groups.commentFiles')}</summary>
								{files.map((f) => (
									<label key={f.id} className="block">
										<input
											type="checkbox"
											checked={attached.includes(f.id)}
											onChange={(e) =>
												setAttached(
													e.target.checked
														? [...attached, f.id]
														: attached.filter((id) => id !== f.id),
												)
											}
										/>{' '}
										{f.name}
									</label>
								))}
							</details>
						)}
						<textarea
							className={control}
							aria-label={t('groups.note')}
							placeholder={t('groups.note')}
							value={note}
							onChange={(e) => setNote(e.target.value)}
						/>
						<div className="flex flex-wrap gap-1">
							{[
								'comment',
								...(i.unread ? ['read'] : []),
								...(active ? ['supplement'] : []),
								...(active || i.status === 'admitting'
									? ['cancel']
									: i.status === 'closed' || i.status === 'canceled'
										? ['reopen']
										: [
												'later',
												'wait',
												'close',
												...(['waiting', 'later'].includes(i.status)
													? ['resume']
													: []),
												...(i.status === 'blocked' && assignments
													? ['retry']
													: []),
												...(i.status === 'succeeded' && assignments
													? [
															...(i.publications.some(
																(p) => p.run === i.run,
															)
																? []
																: ['publish']),
															...(i.revisable ? ['revise'] : []),
														]
													: []),
											]),
							].map((a) => (
								<Button
									variant="outline"
									size="sm"
									key={a}
									disabled={
										busy ||
										([
											'comment',
											'wait',
											'close',
											'publish',
											'revise',
											'supplement',
										].includes(a) &&
											!note.trim())
									}
									onClick={() => void change(a)}
								>
									{t('groups.' + a)}
								</Button>
							))}
						</div>
						{group && assignments && !active && (
							<div className="flex gap-2">
								<select
									className={control}
									value={mid}
									onChange={(e) => setMid(e.target.value)}
								>
									<option value="">{t('groups.human')}</option>
									{group.members.map((m) => (
										<option disabled={m.paused} key={m.id} value={m.id}>
											{m.name}
										</option>
									))}
								</select>
								<Button
									variant="outline"
									disabled={busy}
									onClick={() => void change('assign')}
								>
									{t('groups.reassign')}
								</Button>
							</div>
						)}
					</>
				)}
			</div>
		</details>
	);
}
