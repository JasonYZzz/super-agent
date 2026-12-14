import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, Download, FileUp, MessagesSquare, Plus } from 'lucide-react';
import { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { toast } from 'sonner';

import { ItemList } from './Collaboration';
import { groupKey, requestId, errorLabel, useGroupMode, useGroups } from './data';
import { BotLinks } from './Extensions';
import type { ChatModelConfig } from '@/api';
import { client } from '@/api/client';
import { EditAgentDialog } from '@/components/dialog/EditAgentDialog';
import { BotAvatar } from '@/components/form/BotAvatar';
import { DeskModel } from '@/components/select/DeskModel';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { useAgents } from '@/hooks/useAgents';
import { useWorkbenchDefaults } from '@/hooks/useWorkbenchDefaults';
import { useTranslation } from '@/i18n/useI18n';

type Prefs = {
	model?: ChatModelConfig | null;
	permission?: string;
	notify?: boolean;
	paused?: boolean;
	review_days?: number;
};
type Profile = {
	id: string;
	name: string;
	role: string;
	system_prompt: string;
	preferences: Prefs;
	workspace: string;
	modes: string[];
	version: number;
	global_pause: boolean;
	recent: { id: string; team?: string; name: string }[];
};
type Note = {
	topic: string;
	kind: string;
	body: string;
	description: string;
	revision: string;
	suggestion?: string;
	modified: number;
};
const field = 'w-full min-w-0 rounded-lg border p-2 text-sm bg-background';
const card = 'rounded-2xl border p-4 sm:p-5 space-y-3 min-w-0 bg-card';

export function BotHome() {
	const { aid } = useParams();
	const { t } = useTranslation();
	const mode = useGroupMode();
	const profile = useQuery({
		queryKey: [...groupKey(), 'bot', aid],
		queryFn: () => client.get<Profile>('/workbench/bots/' + aid),
		enabled: mode !== 'off' && !!aid,
		retry: false,
	});
	return (
		<div className="h-full overflow-y-auto">
			<div className="mx-auto max-w-5xl space-y-5 px-4 py-6 sm:px-8">
				<Link
					className="inline-flex items-center gap-1 text-sm text-muted-foreground"
					to="/assistants"
				>
					<ArrowLeft size={16} />
					{t('desk.assistants')}
				</Link>
				{mode === 'off' ? (
					t('groups.groups_disabled')
				) : profile.data ? (
					<ProfileView
						key={aid + '-' + profile.data.version + '-' + profile.data.global_pause}
						p={profile.data}
						write={mode === 'on'}
					/>
				) : profile.error ? (
					errorLabel(profile.error)
				) : (
					t('desk.loading')
				)}
			</div>
		</div>
	);
}

function ProfileView({ p, write }: { p: Profile; write: boolean }) {
	const { t } = useTranslation();
	const [values, set] = useState<Prefs>(p.preferences);
	const [busy, setBusy] = useState(false);
	const [edit, setEdit] = useState(false);
	const { agents, refetch } = useAgents();
	const agent = agents.find((a) => a.id === p.id);
	const cache = useQueryClient();
	const nav = useNavigate();
	const defaults = useWorkbenchDefaults();
	const url = '/workbench/bots/' + p.id;
	const { data: list } = useGroups();
	async function run(kind: string) {
		setBusy(true);
		try {
			const request_id = requestId();
			if (kind === 'save')
				await client.patch(url, {
					request_id,
					version: p.version,
					model: values.model ?? null,
					permission: values.permission ?? 'default',
					notify: values.notify ?? true,
					paused: !!values.paused,
					review_days: values.review_days ?? 0,
				});
			else if (kind === 'pause')
				await client.post('/workbench/bot-pause', { request_id, paused: !p.global_pause });
			else if (kind === 'export') {
				const doc = await client.get(url + '/manifest');
				const a = document.createElement('a');
				a.href = URL.createObjectURL(
					new Blob([JSON.stringify(doc, null, 2)], { type: 'application/json' }),
				);
				a.download = p.name + '.json';
				a.click();
				setTimeout(() => URL.revokeObjectURL(a.href), 1000);
			} else {
				const result = await client.post<{ session_id: string }>(url + '/home', {
					request_id,
					fresh: kind === 'fresh',
					fallback: defaults.model ?? null,
				});
				nav('/chat/' + p.id + '/' + result.session_id);
			}
			await cache.invalidateQueries({ queryKey: groupKey() });
			await cache.invalidateQueries({ queryKey: ['groupPreview'] });
			if (kind === 'save') toast.success(t('groups.saved'));
		} catch (e) {
			toast.error(errorLabel(e));
		} finally {
			setBusy(false);
		}
	}
	return (
		<>
			<header className="flex flex-wrap items-center gap-4">
				<BotAvatar agent={p.id} name={p.name} />
				<div className="min-w-0 flex-1">
					<h1 className="truncate text-2xl font-semibold">{p.name}</h1>
					<p className="line-clamp-2 text-sm text-muted-foreground">
						{p.role || p.system_prompt}
					</p>
				</div>
				{write && (
					<Button variant="outline" onClick={() => setEdit(true)}>
						{t('groups.identity')}
					</Button>
				)}
			</header>
			{edit && agent && (
				<EditAgentDialog
					open
					agent={agent}
					onOpenChange={setEdit}
					onUpdated={() => {
						void refetch();
						void cache.invalidateQueries({ queryKey: groupKey() });
					}}
				/>
			)}
			<div className="flex flex-wrap gap-2">
				{write && (
					<>
						<Button disabled={busy} onClick={() => void run('home')}>
							<MessagesSquare />
							{t('groups.home')}
						</Button>
						<Button variant="outline" disabled={busy} onClick={() => void run('fresh')}>
							<Plus />
							{t('groups.newTask')}
						</Button>
					</>
				)}
				<Button variant="outline" disabled={busy} onClick={() => void run('export')}>
					<Download />
					{t('groups.export')}
				</Button>
			</div>
			<div className="grid items-start gap-5 md:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
				<main className="grid min-w-0 gap-4">
					<BotLinks agent={p.id} />
					<ItemList write={write} agent={p.id} />
					<section className={card}>
						<h2 className="font-semibold">{t('groups.recent')}</h2>
						{p.recent.map((s) => (
							<Link
								className="block truncate text-sm hover:underline"
								key={s.id}
								to={'/chat/' + p.id + '/' + s.id}
							>
								{s.team ? '◉ ' : ''}
								{s.name || s.id}
							</Link>
						))}
						{list
							?.filter((g) => g.members.some((m) => m.agent_id === p.id))
							.map((g) => (
								<Link
									className="block truncate text-sm hover:underline"
									key={g.id}
									to={'/groups/' + g.id}
								>
									# {g.name || t('groups.untitled')}
								</Link>
							))}
					</section>
					<Memory aid={p.id} write={write} />
					<Workers aid={p.id} />
				</main>
				<aside className={card + ' text-sm'}>
					<h2 className="font-semibold">{t('groups.preferences')}</h2>
					<p>
						{t('groups.environment')} · {p.workspace}
					</p>
					<p className="text-xs leading-5 text-muted-foreground">
						{t('groups.precedence')}
					</p>
					<fieldset disabled={!write || busy} className="grid min-w-0 gap-3">
						<DeskModel
							value={values.model ?? null}
							allowClear
							onChange={(model) => set({ ...values, model })}
						/>
						<label>
							{t('groups.permission')}
							<select
								className={field}
								value={values.permission ?? 'default'}
								onChange={(e) => set({ ...values, permission: e.target.value })}
							>
								{p.modes.map((m) => (
									<option key={m}>{m}</option>
								))}
							</select>
						</label>
						<label>
							{t('groups.reviewDays')}
							<input
								type="number"
								min={0}
								max={365}
								className={field}
								value={values.review_days ?? 0}
								onChange={(e) =>
									set({ ...values, review_days: Number(e.target.value) })
								}
							/>
						</label>
						<label>
							<input
								type="checkbox"
								checked={values.notify ?? true}
								onChange={(e) => set({ ...values, notify: e.target.checked })}
							/>{' '}
							{t('groups.notifications')}
						</label>
						<label>
							<input
								type="checkbox"
								checked={!!values.paused}
								onChange={(e) => set({ ...values, paused: e.target.checked })}
							/>{' '}
							{t('groups.pauseBot')}
						</label>
						<p className="text-xs text-muted-foreground">{t('groups.pauseHelp')}</p>
						<Button onClick={() => void run('save')}>{t('groups.save')}</Button>
						<Button variant="outline" onClick={() => void run('pause')}>
							{t(p.global_pause ? 'groups.resumeAll' : 'groups.pauseAll')}
						</Button>
					</fieldset>
				</aside>
			</div>
		</>
	);
}

function Memory({ aid, write }: { aid: string; write: boolean }) {
	const { t } = useTranslation();
	const root = '/agents/' + aid + '/memory';
	const review = '/workbench/bots/' + aid + '/review';
	const cache = useQueryClient();
	const [topic, setTopic] = useState('');
	const key = [...groupKey(), 'memory', aid];
	const notes = useQuery({ queryKey: key, queryFn: () => client.get<{ topics: Note[] }>(root) });
	const proposals = useQuery({
		queryKey: [...key, 'review'],
		queryFn: () => client.get<Note[]>(review),
	});
	const history = useQuery({
		queryKey: [...key, 'history', topic],
		enabled: !!topic,
		queryFn: () => client.get<Note[]>(root + '/' + topic + '/history'),
	});
	const current = history.data?.[0];
	async function apply(n?: Note) {
		try {
			if (!n) await client.post(review + '/later', {});
			else if (n.suggestion)
				await client.stream(root + '/' + n.topic, {
					method: 'PUT',
					body: {
						kind: n.kind,
						description: n.description,
						body: n.suggestion,
						expected_revision: n.revision,
					},
				});
			else
				await client.post(
					root +
						'/' +
						topic +
						'/restore?revision=' +
						n.revision +
						'&expected_revision=' +
						current?.revision,
					{},
				);
		} catch (e) {
			toast.error(errorLabel(e));
		} finally {
			await cache.invalidateQueries({ queryKey: key });
		}
	}
	return (
		<section className={card + ' text-sm'}>
			<h2 className="font-semibold">{t('groups.memory')}</h2>
			{!notes.data?.topics.length && (
				<p className="text-muted-foreground">{t('groups.noMemory')}</p>
			)}
			{proposals.data?.map((n) => (
				<div key={n.revision} className="grid gap-2 rounded-lg border p-3">
					<strong>
						{t('groups.suggestion')} · {n.topic}
					</strong>
					<del className="whitespace-pre-wrap">{n.body}</del>
					<p className="whitespace-pre-wrap">{n.suggestion}</p>
					{write && (
						<>
							<Button onClick={() => void apply(n)}>{t('groups.apply')}</Button>
							<Button variant="outline" onClick={() => void apply()}>
								{t('groups.skip')}
							</Button>
						</>
					)}
				</div>
			))}
			{notes.data?.topics.map((n) => (
				<button key={n.topic} className="mr-3 underline" onClick={() => setTopic(n.topic)}>
					{n.topic}
				</button>
			))}
			{history.data?.map((n, index) => (
				<div className="border-t pt-2" key={n.revision}>
					<p className="text-xs text-muted-foreground">
						{new Date(n.modified * 1000).toLocaleString()} · {n.description}
					</p>
					<p className="my-2 whitespace-pre-wrap [overflow-wrap:anywhere]">{n.body}</p>
					{index > 0 && write && (
						<Button size="sm" variant="outline" onClick={() => void apply(n)}>
							{t('groups.restoreNote')}
						</Button>
					)}
				</div>
			))}
		</section>
	);
}

export function ImportRole({ refresh }: { refresh: () => void }) {
	const { t } = useTranslation();
	const [open, setOpen] = useState(false);
	const [raw, setRaw] = useState('');
	const [checked, setChecked] = useState(false);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState('');
	const nav = useNavigate();
	async function submit() {
		setBusy(true);
		setError('');
		try {
			const data = await client.post<{ id: string; duplicate?: boolean }>(
				'/workbench/bot-import',
				{ manifest: JSON.parse(raw), confirm: checked, request_id: requestId() },
				undefined,
				{ silent: true },
			);
			if (data.duplicate) setError(t('groups.duplicate_bot'));
			else if (checked) {
				refresh();
				setOpen(false);
				nav('/bots/' + data.id);
			} else setChecked(true);
		} catch (e) {
			setError(errorLabel(e));
		} finally {
			setBusy(false);
		}
	}
	return (
		<>
			<Button
				variant="outline"
				onClick={() => {
					setOpen(true);
					setError('');
					setChecked(false);
					setRaw(
						JSON.stringify(
							{
								format: 'super-agent.role.v1',
								name: t('groups.reviewer'),
								system_prompt: t('groups.reviewerPrompt'),
								responsibility: t('groups.reviewer'),
							},
							null,
							2,
						),
					);
				}}
			>
				<FileUp />
				{t('groups.import')}
			</Button>
			<Dialog open={open} onOpenChange={setOpen}>
				<DialogContent aria-describedby={undefined}>
					<DialogTitle>{t('groups.import')}</DialogTitle>
					<p className="text-sm">{t('groups.manifestHelp')}</p>
					<input
						aria-label={t('groups.import')}
						type="file"
						accept=".json"
						onChange={async (e) => {
							const f = e.target.files?.[0];
							if (f) {
								setRaw(await f.text());
								setChecked(false);
							}
						}}
					/>
					<textarea
						className={field + ' font-mono'}
						rows={10}
						value={raw}
						onChange={(e) => {
							setRaw(e.target.value);
							setChecked(false);
						}}
					/>
					{error && (
						<p role="alert" className="text-destructive">
							{error}
						</p>
					)}
					<Button disabled={busy} onClick={() => void submit()}>
						{t(checked ? 'groups.confirmImport' : 'groups.previewImport')}
					</Button>
				</DialogContent>
			</Dialog>
		</>
	);
}

function Workers({ aid }: { aid: string }) {
	const { t } = useTranslation();
	const { data } = useQuery({
		queryKey: [...groupKey(), 'workers', aid],
		queryFn: () =>
			client.get<{
				ttl: number;
				max_active: number;
				snapshot_bytes: number;
				workspace: string;
				workers: {
					id: string;
					session: string;
					agent: string;
					goal: string;
					state: string;
					protection: string;
				}[];
			}>('/workbench/workers', { agent: aid }),
		refetchInterval: 10000,
	});
	if (!data) return null;
	return (
		<details className={card + ' text-sm'}>
			<summary className="cursor-pointer font-semibold">
				{t('groups.workers')} · {data.workers.length}
			</summary>
			<p className="text-xs text-muted-foreground">
				{t('groups.limits', {
					count: data.max_active,
					ttl: data.ttl,
					mb: Math.round(data.snapshot_bytes / 1048576),
				})}
			</p>
			{data.workers.map((job) => (
				<div key={job.id} className="grid gap-1">
					<Link
						className="truncate underline"
						to={'/chat/' + job.agent + '/' + job.session + '#' + job.id}
					>
						{job.goal}
					</Link>
					<span className="text-xs text-muted-foreground">
						{t('groups.' + job.state, { defaultValue: job.state })} ·{' '}
						{t('groups.protect_' + job.protection)}
					</span>
				</div>
			))}
		</details>
	);
}
