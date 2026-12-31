import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { toast } from 'sonner';

import type { ChatModelConfig } from '@/api';
import { client } from '@/api/client';
import { assistantScope } from '@/api/runs';
import { DeskModel } from '@/components/select/DeskModel';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { useAgents } from '@/hooks/useAgents';
import { useProjects } from '@/hooks/useProjects';
import { useWorkbenchDefaults } from '@/hooks/useWorkbenchDefaults';
import { useTranslation } from '@/i18n/useI18n';
import { errorLabel, requestId, useCollaboration } from '@/pages/groups/data';

type Item = { id: string; state: string; version: number };
type Batch = Item & { paths: string[]; head: string; bytes: number };
type Grant = Item & {
	root?: string;
	agent: string;
	paths: string[];
	expires: number;
	mode: string;
	step?: string;
};
type Transfer = Item & {
	expired: boolean;
	worker: string;
	paths: string[];
	confirmation: string;
	expires: number;
};
type Access = Item & { subject: string; expires: number; role: string };
type Reminder = Item & { root: string };
type Desk = {
	access: Access[];
	reminder: Reminder[];
	baseline: Batch[];
	grant: Grant[];
	handoff: Transfer[];
};
type Worker = Item & {
	recovery?: { layers: string[]; manifest: string };
	agent: string;
	stage: string;
	model: string;
	actual_model?: string;
	knowledge_changed?: boolean;
	access: string;
	delivery?: string;
	tokens?: number;
	changed: string[];
};
type Patch = Item & { files: { path: string; patch: string }[]; digest: string };
type Inspection = {
	fingerprint: string;
	head: string;
	size: number;
	protected_bytes: number;
	changes: Record<string, { index: string; work: string; size: number; binary: boolean }>;
};
type Role = Item & {
	name: string;
	agent?: string;
	baseline: string;
	responsibility: string;
	runtime: string;
	target: string;
	document: string;
	matches: string[];
	model?: string;
	blocker?: string;
	probe?: { digest: string };
};
type Proof = {
	id: string;
	name: string;
	sha256: string;
	coverage: string;
	environment: string;
	limitations: string;
};
type Delivery = Item & {
	tested: boolean;
	proofs: Proof[];
	report_data?: { text: string; limitations: string };
	previous?: string;
};
type Note = Item & {
	active?: boolean;
	visibility?: string;
	kind: string;
	text: string;
	topic: string;
	previous?: string;
	role?: string;
	source: string;
};
type Incoming = Item & { goal: string; agent: string; access?: string };
type Shared = {
	bots: string[];
	role: string;
	rights: string[];
	tasks: Incoming[];
	deliveries: Delivery[];
	knowledge: Note[];
};
type Action = (path: string, body: object, done?: (result: Item) => void) => void;
const field = 'w-full min-w-0 rounded-md border bg-background p-2 text-sm';
const section = 'grid min-w-0 grid-cols-1 gap-2 rounded-lg border p-3';
const summary = 'cursor-pointer py-1 font-medium';
const compact = (id: string) => id.slice(0, 10);

function useRead<T>(url: string, enabled = true) {
	return useQuery({
		queryKey: ['project-desk', ...assistantScope(), url],
		queryFn: ({ signal }) =>
			client.get<T>(url, undefined, { signal, silent: url.endsWith('/inventory') }),
		enabled,
		staleTime: 0,
		refetchInterval: url.endsWith('/shared') || url.endsWith('/notices') ? 5000 : false,
		gcTime: 0,
		retry: false,
	});
}

export function ProjectDesk({ project, worker }: { project?: string; worker?: string }) {
	const { t } = useTranslation();
	const enabled = useCollaboration()?.multi_bot?.projects;
	const [open, setOpen] = useState(false);
	if (!enabled) return null;
	return (
		<Dialog open={open} onOpenChange={setOpen}>
			<DialogTrigger asChild>
				<Button
					type="button"
					variant="outline"
					size="sm"
					data-project-desk={project ?? 'all'}
				>
					{t(worker ? 'collab.inspectWorker' : 'collab.title')}
				</Button>
			</DialogTrigger>
			<DialogContent
				className="max-h-[90dvh] w-[94vw] overflow-y-auto sm:max-w-2xl"
				aria-describedby={undefined}
			>
				<DialogTitle>{t('collab.title')}</DialogTitle>
				{open && <SelectProject project={project} worker={worker} />}
			</DialogContent>
		</Dialog>
	);
}

function SelectProject({ project, worker }: { project?: string; worker?: string }) {
	const { t } = useTranslation();
	const { projects } = useProjects();
	const [chosen, setChosen] = useState(project ?? '');
	const caps = useCollaboration()?.multi_bot;
	const invited = useRead<{ id: string; name: string; role: string }[]>(
		'/project-collaboration/invitations',
		!!caps?.sharing && !project,
	);
	const items = [
		...projects.filter((p) => !p.archived),
		...(invited.error ? [] : (invited.data ?? [])),
	];
	const id = chosen || items[0]?.id;
	return (
		<div className="grid min-w-0 grid-cols-1 gap-3 text-sm wrap-anywhere">
			{!project && (
				<select
					className={field}
					aria-label={t('projects.title')}
					value={id ?? ''}
					onChange={(e) => setChosen(e.target.value)}
				>
					{items.map((p) => (
						<option key={p.id} value={p.id}>
							{p.name} · {compact(p.id)}
						</option>
					))}
				</select>
			)}
			{id && invited.data?.some((item) => item.id === id) ? (
				<Invited key={id} pid={id} />
			) : id ? (
				<Workspace key={id} pid={id} initial={worker} />
			) : (
				<p>{t('collab.select')}</p>
			)}
		</div>
	);
}

function Workspace({ pid, initial }: { pid: string; initial?: string }) {
	const { t } = useTranslation();
	const caps = useCollaboration()?.multi_bot;
	const base = '/project-collaboration/' + pid;
	const cache = useQueryClient();
	const { agents, refetch } = useAgents();
	const [worker, setWorker] = useState(initial ?? '');
	const [delivery, setDelivery] = useState('');
	const desk = useRead<Desk>(base + '/desk');
	const workers = useRead<Worker[]>(base + '/workers');
	const roles = useRead<Role[]>(base + '/roles');
	const shared = useRead<Shared>(base + '/shared');
	const ops = useRead<{
		queued: number;
		backlog: number;
		tokens: number;
		oldest_wait: number;
		alerts?: string[];
	}>(base + '/operations', !!caps?.operations);
	const refresh = async () => {
		await cache.invalidateQueries({ queryKey: ['project-desk', ...assistantScope()] });
	};
	const send = useMutation({
		mutationFn: ({
			path,
			body,
		}: {
			path: string;
			body: object;
			done?: (result: Item) => void;
		}) => client.post<Item>(base + path, { request_id: requestId(), ...body }),
		onSuccess: async (result, vars) => {
			vars.done?.(result);
			await refresh();
			if (vars.path.startsWith('/roles/')) await refetch();
		},
		onError: (e) => toast.error(errorLabel(e)),
	});
	const act: Action = (path, body, done) => send.mutate({ path, body, done });
	const agentName = (id: string) =>
		(agents.find((a) => a.id === id)?.data.name ?? '') + ' · ' + compact(id);
	const selected = workers.data?.find((w) => w.id === worker);
	if (desk.error || workers.error || roles.error || shared.error)
		return <p role="alert">{t('delegation.error')}</p>;
	if (!desk.data) return <p role="status">{t('desk.loading')}</p>;
	return (
		<>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<code>{pid}</code>
				<Button variant="outline" size="sm" onClick={() => void refresh()}>
					{t('desk.reload')}
				</Button>
			</div>
			{ops.data && (
				<p role="status">
					{t('collab.load', { queued: ops.data.queued, backlog: ops.data.backlog })} ·{' '}
					{ops.data.tokens ?? '—'} tokens {ops.data.alerts?.join(' ')}
				</p>
			)}
			{send.error && <p role="alert">{errorLabel(send.error)}</p>}
			<fieldset className="grid min-w-0 grid-cols-1 gap-3" disabled={send.isPending}>
				{caps?.write && (
					<Setup
						tasks={shared.data?.tasks ?? []}
						pid={pid}
						desk={desk.data}
						act={act}
						roles={roles.data ?? []}
					/>
				)}
				{caps?.write && shared.data && (
					<Governance act={act} pid={pid} desk={desk.data} shared={shared.data} />
				)}
				<details open={!!initial} className={section}>
					<summary className={summary}>
						{t('collab.workers')} · {workers.data?.length ?? 0}
					</summary>
					{workers.data?.map((w) => (
						<button
							type="button"
							key={w.id}
							className="my-1 block w-full rounded border p-2 text-left aria-pressed:bg-muted"
							aria-pressed={worker === w.id}
							onClick={() => setWorker(w.id)}
						>
							{agentName(w.agent)} · {w.model} ·{' '}
							{t('collab.' + w.stage, { defaultValue: w.stage })} ·{' '}
							{t('collab.' + w.state, { defaultValue: w.state })} · {w.tokens ?? '—'}{' '}
							tokens
							{w.knowledge_changed && <p>{t('collab.changed')}</p>}
						</button>
					))}
					{selected && (
						<Review
							key={selected.id + '-' + selected.version}
							base={base}
							worker={selected}
							transfers={desk.data.handoff}
							act={act}
						/>
					)}
				</details>
				<details className={section}>
					<summary className={summary}>
						{t('collab.files')} · {shared.data?.deliveries.length ?? 0}
					</summary>
					{shared.data?.deliveries.map((d) => (
						<button
							type="button"
							className="my-2 block underline"
							key={d.id}
							onClick={() => setDelivery(d.id)}
						>
							{compact(d.id)} · {t('collab.' + d.state, { defaultValue: d.state })} ·{' '}
							{t(d.tested ? 'collab.tested' : 'collab.untested')}
						</button>
					))}
					{delivery && (
						<Evidence
							key={delivery}
							url={base + '/deliveries/' + delivery}
							select={setDelivery}
						/>
					)}
				</details>
				{caps?.channels && <ChannelDesk base={base} act={act} writable={!!caps.write} />}
				{caps?.knowledge && (
					<details className={section}>
						<summary className={summary}>{t('collab.knowledge')}</summary>
						{shared.data?.knowledge.map((n) => (
							<div key={n.id} className="my-2 space-y-1">
								<strong>
									{n.topic} · v{n.version} · {n.state}
								</strong>
								<p>{n.text}</p>
								<small>
									{n.source} · {n.role && agentName(n.role)}
								</small>
								<div className="flex flex-wrap gap-2">
									{(n.state === 'pending'
										? ['approve', 'reject']
										: n.state === 'approved'
											? n.previous
												? ['rollback', 'revoke']
												: ['revoke']
											: []
									).map((a) => (
										<Button
											variant="outline"
											size="sm"
											key={a}
											onClick={() =>
												act('/knowledge/' + n.id, {
													action: a,
													version: n.version,
												})
											}
										>
											{t('collab.' + a)}
										</Button>
									))}
								</div>
							</div>
						))}
					</details>
				)}
			</fieldset>
		</>
	);
}

function Setup({
	pid,
	desk,
	roles,
	act,
	tasks,
}: {
	tasks: Incoming[];
	pid: string;
	desk: Desk;
	roles: Role[];
	act: Action;
}) {
	const { t } = useTranslation();
	const caps = useCollaboration()?.multi_bot;
	const { agents } = useAgents();
	const defaults = useWorkbenchDefaults();
	const [model, setModel] = useState<ChatModelConfig | null>(defaults.model);
	const [paths, setPaths] = useState('');
	const [inspection, setInspection] = useState<Inspection>();
	const [goal, setGoal] = useState('');
	const [mode, setMode] = useState('read');
	const [task, setTask] = useState<Incoming>();
	const [exclude, setExclude] = useState<string[]>([]);
	const { local } = useProjects();
	const [agent, setAgent] = useState('');
	const [baseline, setBaseline] = useState('');
	const [prompt, setPrompt] = useState('');
	const [substitute, setSubstitute] = useState(false);
	const chosen = desk.baseline.find((b) => b.id === baseline) ?? desk.baseline.at(-1);
	const rolesHere = roles.filter((r) => r.baseline === chosen?.id);
	const names = paths
		.split('\n')
		.map((n) => n.trim())
		.filter(Boolean);
	const available = agents.filter(
		(a) => a.editable && a.data.chat_config.invite_config.invitable,
	);
	const inventory = useRead<{
		files: number;
		bytes: number;
		excess: number;
		limit: number;
		untracked: number;
		staged: number;
	}>('/project-collaboration/' + pid + '/inventory', local);
	const role = rolesHere.find((r) => r.agent === agent && r.state === 'ready');
	return (
		<>
			<details className={section}>
				<summary className={summary}>
					{t('collab.baseline')} · {desk.baseline.length}
				</summary>
				<div className="grid gap-2">
					{!local ? (
						<label>
							{t('collab.uploadFiles')}
							<input
								className={field}
								type="file"
								multiple
								accept=".md,.txt,.json,.log"
								onChange={async (e) => {
									const files = Array.from(e.target.files ?? []);
									if (
										!files.length ||
										files.reduce((sum, f) => sum + f.size, 0) >
											2 * 1024 * 1024 ||
										new Set(files.map((f) => f.name)).size !== files.length
									) {
										toast.error(t('delegation.error'));
										return;
									}
									act(
										'/materials',
										{
											files: Object.fromEntries(
												await Promise.all(
													files.map(async (f) => [
														f.name,
														await f.text(),
													]),
												),
											),
										},
										(r) => setBaseline(r.id),
									);
								}}
							/>
						</label>
					) : (
						<>
							{inventory.data && <p>{t('collab.inventory', inventory.data)}</p>}
							{inventory.error && <p role="alert">{t('collab.git')}</p>}
							<label>
								{t('collab.paths')}
								<textarea
									className={field}
									rows={3}
									value={paths}
									placeholder={'README.md\nroles/notes.md'}
									onChange={(e) => {
										setPaths(e.target.value);
										setInspection(undefined);
									}}
								/>
							</label>
							<Button
								size="sm"
								disabled={!names.length || !inventory.data || inventory.isError}
								onClick={() =>
									act('/inspect', { names }, (r) =>
										setInspection(r as unknown as Inspection),
									)
								}
							>
								{t('collab.preview')}
							</Button>
							{inspection && !inventory.isError && (
								<>
									<code>
										{inspection.head} · {inspection.protected_bytes} B
									</code>
									{Object.entries(inspection.changes).map(([name, s]) => (
										<p key={name}>
											{name} · {s.index} → {s.work} · {s.size} B{' '}
											{s.binary ? 'binary' : ''}
										</p>
									))}
									<Button
										onClick={() =>
											act(
												'/baselines',
												{
													names,
													fingerprint: inspection.fingerprint,
													previous: chosen?.id,
												},
												(r) => {
													setBaseline(r.id);
													setInspection(undefined);
												},
											)
										}
									>
										{t('collab.protect')}
									</Button>
								</>
							)}
						</>
					)}
					{chosen && (
						<>
							<select
								aria-label={t('collab.baseline')}
								className={field}
								value={chosen.id}
								onChange={(e) => setBaseline(e.target.value)}
							>
								{desk.baseline.map((b) => (
									<option key={b.id} value={b.id}>
										{compact(b.id)} · {b.bytes} B
									</option>
								))}
							</select>
							<code>{chosen.id}</code>
						</>
					)}
				</div>
			</details>
			{chosen && (
				<details className={section}>
					<summary className={summary}>
						{t('collab.grants')} · {rolesHere.length}
					</summary>
					<div className="grid min-w-0 grid-cols-1 gap-2">
						<select
							aria-label={t('collab.agent')}
							className={field}
							value={agent}
							onChange={(e) => setAgent(e.target.value)}
						>
							<option value="">{t('collab.agent')}</option>
							{available.map((a) => (
								<option key={a.id} value={a.id}>
									{a.data.name} · {compact(a.id)}
								</option>
							))}
						</select>
						{rolesHere.some((r) => !['ready', 'rejected'].includes(r.state)) && (
							<>
								<DeskModel value={model} onChange={setModel} />
								<label>
									<input
										type="checkbox"
										checked={substitute}
										onChange={(e) => setSubstitute(e.target.checked)}
									/>{' '}
									{t('collab.substitute')}
								</label>
							</>
						)}
						{rolesHere.map((r) => (
							<article className={section} key={r.id}>
								<strong>
									{r.name} · {r.runtime} · {r.target} · {r.state}
								</strong>
								<p>{r.responsibility}</p>
								<small>
									{r.document} · {r.probe?.digest ?? r.blocker} · {r.model}
								</small>
								{r.matches.length > 0 && <p>{r.matches.join(', ')}</p>}
								{!['ready', 'rejected'].includes(r.state) && (
									<div className="flex flex-wrap gap-1">
										{['create', 'reuse', 'reject'].map((action) => (
											<Button
												variant="outline"
												size="sm"
												key={action}
												disabled={
													action === 'create'
														? !!r.agent || !!r.matches.length
														: action === 'reuse' && !agent && !r.agent
												}
												onClick={() =>
													act(
														'/roles/' + r.id,
														{
															action,
															version: r.version,
															model,
															agent_id:
																action === 'reuse'
																	? (r.agent ?? agent)
																	: undefined,
															allow_substitution: substitute,
														},
														() => setSubstitute(false),
													)
												}
											>
												{t('collab.' + action)}
											</Button>
										))}
									</div>
								)}
							</article>
						))}
						<label>
							{tasks.some((x) => x.state === 'pending') && (
								<select
									className={field}
									value={task?.id ?? ''}
									aria-label={t('collab.incoming')}
									onChange={(e) => {
										const x = tasks.find((x) => x.id === e.target.value);
										setTask(x);
										setAgent(x?.agent ?? '');
										setGoal(x?.goal ?? '');
										setMode('read');
									}}
								>
									<option value="">{t('collab.incoming')}</option>
									{tasks
										.filter((x) => x.state === 'pending')
										.map((x) => (
											<option key={x.id} value={x.id}>
												{x.goal}
											</option>
										))}
								</select>
							)}
							{t('collab.goal')}
							<textarea
								value={goal}
								className={field}
								onChange={(e) => setGoal(e.target.value)}
							/>
						</label>
						<select
							aria-label={t('collab.mode')}
							value={mode}
							className={field}
							onChange={(e) => setMode(e.target.value)}
						>
							{[
								'read',
								'isolated',
								...(local && caps?.handoff ? ['handoff'] : []),
							].map((m) => (
								<option key={m} value={m}>
									{t('collab.' + m)}
								</option>
							))}
						</select>
						<p>
							{t('collab.allowed')}
							{chosen.paths.map((path) => (
								<label key={path} className="block">
									<input
										type="checkbox"
										checked={!exclude.includes(path)}
										onChange={(e) =>
											setExclude(
												e.target.checked
													? exclude.filter((f) => f !== path)
													: [...exclude, path],
											)
										}
									/>{' '}
									{path}
								</label>
							))}
						</p>
						<Button
							disabled={
								!agent ||
								!goal.trim() ||
								chosen.paths.every((path) => exclude.includes(path))
							}
							onClick={() =>
								act(
									'/grants',
									{
										agent_id: agent,
										goal: goal.trim(),
										mode,
										paths: chosen.paths.filter(
											(path) => !exclude.includes(path),
										),
										initiated_by: task?.access,
										task_request: task?.id,
										baseline: chosen.id,
										role_id: role?.id,
									},
									(r) =>
										setPrompt(
											JSON.stringify({
												agent_id: agent,
												goal: goal.trim(),
												grant: r.id,
												stage: mode === 'read' ? 'check' : 'write',
												acceptance: goal.trim(),
											}),
										),
								)
							}
						>
							{t('collab.grant')}
						</Button>
						{prompt && (
							<label>
								{t('collab.copy')}
								<textarea
									className={field}
									readOnly
									value={prompt}
									onFocus={(e) => e.target.select()}
								/>
							</label>
						)}
						{desk.grant
							.filter((g) => g.state === 'active')
							.map((g) => (
								<div
									key={g.id}
									className="flex flex-wrap items-center justify-between gap-1"
								>
									<span>
										{g.id} · {compact(g.agent)} · {g.mode} ·{' '}
										{new Date(g.expires * 1000).toLocaleString()}
									</span>
									<Button
										variant="outline"
										size="sm"
										onClick={() =>
											act('/grants/' + g.id + '/revoke', {
												version: g.version,
											})
										}
									>
										{t('collab.revoke')}
									</Button>
								</div>
							))}
					</div>
				</details>
			)}
		</>
	);
}

function Review({
	worker,
	base,
	transfers,
	act,
}: {
	worker: Worker;
	base: string;
	transfers: Transfer[];
	act: Action;
}) {
	const { t } = useTranslation();
	const caps = useCollaboration()?.multi_bot;
	const path = '/workers/' + worker.id;
	const patch = useRead<Patch>(base + path + '/patch');
	const [reason, setReason] = useState('');
	const [suggest, setSuggest] = useState(false);
	const [paths, setPaths] = useState<string[]>([]);
	const [environment, setEnvironment] = useState('');
	const [coverage, setCoverage] = useState('code_review');
	const [file, setFile] = useState<File>();
	const [explanation, setExplanation] = useState('');
	const info = patch.data;
	if (!info || patch.error)
		return <p role="status">{t(patch.error ? 'delegation.error' : 'desk.loading')}</p>;
	const pending = transfers.find(
		(x) => x.worker === worker.id && ['pending', 'unknown', 'applying'].includes(x.state),
	);
	const actions = pending
		? []
		: worker.state === 'reported'
			? ['accept', 'return', 'retain']
			: worker.state === 'retained'
				? ['release']
				: ['accepted', 'delivered', 'returned', 'discarded', 'failed', 'canceled'].includes(
							worker.state,
					  )
					? ['retain', 'recycle']
					: [];
	async function attach(file: File) {
		const bytes = new Uint8Array(await file.arrayBuffer());
		let raw = '';
		for (const b of bytes) raw += String.fromCharCode(b);
		act(path + '/evidence', {
			version: info?.version,
			environment,
			coverage,
			kind: /\.(png|jpg)$/.test(file.name) ? 'screenshot' : 'log',
			name: file.name,
			content: btoa(raw),
		});
	}
	return (
		<div className={section}>
			<p>
				{worker.recovery && (
					<span className="block">
						{t('collab.recovery')} · {worker.recovery.layers.join(', ')} ·{' '}
						{worker.recovery.manifest}
					</span>
				)}
				{t('collab.patch')} · {info.files.length}
			</p>
			{info.files.map((f) => (
				<div key={f.path}>
					<label>
						{worker.state === 'accepted' && !pending && worker.access === 'handoff' && (
							<input
								type="checkbox"
								checked={paths.includes(f.path)}
								onChange={(e) =>
									setPaths(
										e.target.checked
											? [...paths, f.path]
											: paths.filter((x) => x !== f.path),
									)
								}
							/>
						)}{' '}
						{f.path}
					</label>
					<pre className="max-h-64 overflow-auto rounded bg-muted p-2 text-xs whitespace-pre-wrap">
						{f.patch}
					</pre>
				</div>
			))}
			{caps?.write && ['reported', 'returned'].includes(worker.state) && (
				<details>
					<summary className={summary}>{t('collab.attach')}</summary>
					<input
						className={field}
						type="file"
						accept=".txt,.log,.json,.png,.jpg,.md"
						aria-label={t('collab.attach')}
						onChange={(e) => setFile(e.target.files?.[0])}
					/>
					<select
						className={field}
						value={coverage}
						onChange={(e) => setCoverage(e.target.value)}
						aria-label={t('collab.coverage')}
					>
						{['code_review', 'automated', 'device', 'human'].map((v) => (
							<option key={v} value={v}>
								{t('collab.' + v)}
							</option>
						))}
					</select>
					<input
						className={field}
						aria-label={t('collab.environment')}
						placeholder={t('collab.environment')}
						value={environment}
						onChange={(e) => setEnvironment(e.target.value)}
					/>
					<Button
						disabled={!file || file.size > 2097152 || !environment.trim()}
						onClick={() => file && void attach(file)}
					>
						{t('collab.upload')}
					</Button>
				</details>
			)}
			{caps?.write && !pending && actions.length > 0 && (
				<>
					<label>
						{t('collab.review')}
						<textarea
							className={field}
							value={reason}
							onChange={(e) => setReason(e.target.value)}
						/>
					</label>
					{worker.state === 'reported' && caps.knowledge && (
						<label>
							<input
								type="checkbox"
								checked={suggest}
								onChange={(e) => setSuggest(e.target.checked)}
							/>{' '}
							{t('collab.suggest')}
						</label>
					)}
					<div className="flex flex-wrap gap-2">
						{actions.map((action) => (
							<Button
								variant="outline"
								size="sm"
								key={action}
								disabled={!reason.trim()}
								onClick={() =>
									act(path + '/review', {
										action,
										reason,
										version: info.version,
										patch: info.digest,
										suggest,
									})
								}
							>
								{t('collab.' + action)}
							</Button>
						))}
					</div>
				</>
			)}
			{worker.access === 'handoff' &&
				caps?.handoff &&
				worker.state === 'accepted' &&
				(pending ? (
					<div className={section}>
						<p>
							{pending.paths.join(', ')} · {pending.state} ·{' '}
							{new Date(pending.expires * 1000).toLocaleString()}
						</p>
						<label className="block">
							{t('collab.reconcileReason')}
							<input
								className="block w-full border rounded p-2"
								value={explanation}
								onChange={(e) => setExplanation(e.target.value)}
							/>
						</label>
						<Button
							variant="outline"
							disabled={!explanation.trim()}
							onClick={() =>
								act('/handoffs/' + pending.id + '/reconcile', {
									version: pending.version,
									reason: explanation,
								})
							}
						>
							{t(
								pending.state === 'pending'
									? 'collab.withdraw'
									: 'collab.verifyOnly',
							)}
						</Button>
						<Button
							disabled={pending.expired}
							variant="destructive"
							onClick={() =>
								act('/handoffs/' + pending.id + '/apply', {
									confirmation: pending.confirmation,
								})
							}
						>
							{t('collab.apply')}
						</Button>
					</div>
				) : (
					<Button
						disabled={!paths.length}
						onClick={() =>
							act(path + '/handoff', {
								version: info.version,
								paths,
								patch: info.digest,
							})
						}
					>
						{t('collab.prepare')}
					</Button>
				))}
		</div>
	);
}

function Evidence({ url, select }: { url: string; select: (id: string) => void }) {
	const { t } = useTranslation();
	const evidence = useRead<Delivery>(url);
	const d = evidence.data;
	async function download(p: Proof) {
		try {
			const response = await client.stream(url + '/evidence/' + p.id, { silent: true });
			if (!response.ok) throw new Error();
			const a = document.createElement('a');
			a.href = URL.createObjectURL(await response.blob());
			a.download = p.name;
			a.click();
			setTimeout(() => URL.revokeObjectURL(a.href), 30000);
		} catch {
			toast.error(t('delegation.error'));
		}
	}
	if (!d || evidence.error)
		return <p role="status">{t(evidence.error ? 'delegation.error' : 'desk.loading')}</p>;
	return (
		<div className={section}>
			<p>{d.report_data?.text}</p>
			<p>{d.report_data?.limitations}</p>
			{d.previous && (
				<button type="button" className="underline" onClick={() => select(d.previous!)}>
					{t('collab.previous')}
				</button>
			)}
			{d.proofs.map((p) => (
				<button
					type="button"
					key={p.id}
					className="text-left underline"
					onClick={() => void download(p)}
				>
					{p.name} · {compact(p.sha256)} · {p.environment} · {t('collab.' + p.coverage)} ·{' '}
					{p.limitations}
				</button>
			))}
		</div>
	);
}

function Invited({ pid }: { pid: string }) {
	const { t } = useTranslation();
	const base = '/project-collaboration/' + pid;
	const query = useRead<Shared>(base + '/shared');
	const d = query.data;
	const [goal, setGoal] = useState('');
	const [agent, setAgent] = useState('');
	const [delivery, setDelivery] = useState('');
	const ask = useMutation({
		mutationFn: () =>
			client.post(base + '/tasks', { request_id: requestId(), goal, agent_id: agent }),
		onSuccess: () => {
			setGoal('');
			void query.refetch();
		},
	});
	if (query.error || !d)
		return <p role="status">{t(query.error ? 'delegation.error' : 'desk.loading')}</p>;
	return (
		<div className={section}>
			<p>
				{t('collab.' + d.role)} · {d.rights.join(', ')}
			</p>
			{d.rights.includes('dispatch') && d.bots.length > 0 && (
				<>
					<select
						aria-label={t('collab.agent')}
						className={field}
						value={agent}
						onChange={(e) => setAgent(e.target.value)}
					>
						<option value="">{t('collab.agent')}</option>
						{d.bots.map((id) => (
							<option key={id}>{id}</option>
						))}
					</select>
					<label>
						{t('collab.goal')}
						<textarea
							className={field}
							value={goal}
							onChange={(e) => setGoal(e.target.value)}
						/>
					</label>
					<Button
						disabled={!goal.trim() || !agent || ask.isPending}
						onClick={() => ask.mutate()}
					>
						{t('collab.request')}
					</Button>
					{ask.error && <p role="alert">{errorLabel(ask.error)}</p>}
				</>
			)}
			{d.tasks.map((x) => (
				<p key={x.id}>
					{x.goal} · {x.state}
				</p>
			))}
			{d.knowledge.map((n) => (
				<div key={n.id}>
					<strong>
						{n.topic} · v{n.version}
					</strong>
					<p>{n.text}</p>
				</div>
			))}
			{d.deliveries.map((x) => (
				<button
					type="button"
					className="underline"
					disabled={!d.rights.includes('download')}
					key={x.id}
					onClick={() => setDelivery(x.id)}
				>
					{compact(x.id)} · {t(x.tested ? 'collab.tested' : 'collab.untested')}
				</button>
			))}
			{delivery && d.deliveries.some((x) => x.id === delivery) && (
				<Evidence
					key={delivery}
					url={base + '/deliveries/' + delivery}
					select={setDelivery}
				/>
			)}
		</div>
	);
}

function Governance({
	act,
	pid,
	desk,
	shared,
}: {
	act: Action;
	pid: string;
	desk: Desk;
	shared: Shared;
}) {
	const { t } = useTranslation();
	const caps = useCollaboration()?.multi_bot;
	const [subject, setSubject] = useState('');
	const [role, setRole] = useState('guest');
	const [topic, setTopic] = useState('');
	const [text, setText] = useState('');
	const [team, setTeam] = useState(false);
	const [resources, setResources] = useState<string[]>([]);
	const [agent, setAgent] = useState('');
	const { agents } = useAgents();
	const notices = useRead<(Item & { step: string; cause: string })[]>(
		'/project-collaboration/' + pid + '/notices',
		!!caps?.operations,
	);
	const roots = [...new Set(desk.grant.map((g) => g.root).filter(Boolean))];
	if (!caps?.sharing && !caps?.knowledge && !caps?.operations) return null;
	return (
		<details className={section}>
			<summary className={summary}>
				{t('collab.shared')} · {notices.data?.length ?? 0}
			</summary>
			<div className="grid min-w-0 grid-cols-1 gap-2">
				{caps?.sharing && (
					<>
						<label>
							{t('collab.subject')}
							<input
								className={field}
								value={subject}
								onChange={(e) => setSubject(e.target.value)}
							/>
						</label>
						<select
							aria-label={t('collab.shared')}
							className={field}
							value={role}
							onChange={(e) => setRole(e.target.value)}
						>
							{['guest', 'observer', 'executor'].map((r) => (
								<option value={r} key={r}>
									{t('collab.' + r)}
								</option>
							))}
						</select>
						{role === 'executor' && (
							<select
								className={field}
								value={agent}
								aria-label={t('collab.agent')}
								onChange={(e) => setAgent(e.target.value)}
							>
								<option value="">{t('collab.agent')}</option>
								{agents
									.filter(
										(a) =>
											a.editable &&
											a.data.chat_config.invite_config.invitable,
									)
									.map((a) => (
										<option key={a.id} value={a.id}>
											{a.data.name} · {compact(a.id)}
										</option>
									))}
							</select>
						)}
						<p>{t('collab.scope')}</p>
						{shared.deliveries
							.filter((d) => d.state === 'accepted')
							.map((d) => (
								<label key={d.id}>
									<input
										type="checkbox"
										checked={resources.includes(d.id)}
										onChange={(e) =>
											setResources(
												e.target.checked
													? [...resources, d.id]
													: resources.filter((x) => x !== d.id),
											)
										}
									/>{' '}
									{d.id}
								</label>
							))}
						<Button
							disabled={!/^[a-f0-9]{64}$/.test(subject)}
							onClick={() =>
								act(
									'/access',
									{
										role,
										subject,
										bots: agent && role === 'executor' ? [agent] : [],
										resources,
										history: resources.length > 0,
									},
									() => {
										setSubject('');
										setResources([]);
										setAgent('');
									},
								)
							}
						>
							{t('collab.share')}
						</Button>
						{desk.access
							.filter((a) => a.state === 'active')
							.map((a) => (
								<div key={a.id}>
									{compact(a.subject)} · {t('collab.' + a.role)} ·{' '}
									{new Date(a.expires * 1000).toLocaleString()}{' '}
									<Button
										size="sm"
										variant="outline"
										onClick={() =>
											act('/access/' + a.id + '/revoke', {
												version: a.version,
											})
										}
									>
										{t('collab.revoke')}
									</Button>
								</div>
							))}
					</>
				)}
				{caps?.knowledge && (
					<>
						<label>
							{t('collab.topic')}
							<input
								className={field}
								value={topic}
								onChange={(e) => setTopic(e.target.value)}
							/>
						</label>
						<label>
							{t('collab.detail')}
							<textarea
								className={field}
								value={text}
								onChange={(e) => setText(e.target.value)}
							/>
						</label>
						<label>
							<input
								type="checkbox"
								checked={team}
								onChange={(e) => setTeam(e.target.checked)}
							/>{' '}
							{t('collab.team')}
						</label>
						<Button
							disabled={!topic.trim() || !text.trim()}
							onClick={() => {
								const visibility = team ? 'team' : 'private';
								const previous = shared.knowledge.find(
									(n) =>
										n.topic === topic &&
										n.active &&
										n.visibility === visibility &&
										!n.role,
								)?.id;
								act(
									'/knowledge',
									{ topic, text, visibility, source: 'manual', previous },
									() => {
										setText('');
										setTopic('');
										setTeam(false);
									},
								);
							}}
						>
							{t('collab.publish')}
						</Button>
					</>
				)}
				{caps?.operations && (
					<>
						{roots.map((root) => (
							<Button
								variant="outline"
								key={root}
								onClick={() =>
									act('/reminders', {
										root,
										timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
									})
								}
							>
								{t('collab.follow')} · {root?.slice(0, 8)}
							</Button>
						))}
						{desk.reminder
							.filter((r) => r.state === 'active')
							.map((r) => (
								<Button
									variant="outline"
									key={r.id}
									onClick={() =>
										act('/reminders/' + r.id + '/pause', { version: r.version })
									}
								>
									{t('collab.pause')} · {compact(r.root)}
								</Button>
							))}
						{notices.data?.map((n) => (
							<div key={n.id}>
								{compact(n.step)} · {n.cause}{' '}
								<Button
									size="sm"
									onClick={() =>
										act('/notices/' + n.id + '/dismiss', { version: n.version })
									}
								>
									{t('collab.dismiss')}
								</Button>
							</div>
						))}
					</>
				)}
			</div>
		</details>
	);
}

type ChannelRequest = Item & {
	organization: string;
	resource: string;
	thread: string;
	provider: string;
	text: string;
	actions: string[];
	progress?: { id: string; state: string; accepted: number } | null;
};
type Outbound = Item & { provider: string; root: string; receipt?: string; request: string };

function ChannelDesk({ base, act, writable }: { base: string; act: Action; writable: boolean }) {
	const { t } = useTranslation();
	const inbox = useRead<ChannelRequest[]>(base + '/requests');
	const queue = useRead<Outbound[]>(base + '/outbound');
	return (
		<details className={section}>
			<summary className={summary}>{t('collab.channelDesk')}</summary>
			{(inbox.error || queue.error) && <p role="alert">{t('delegation.error')}</p>}
			{inbox.data?.map((item) => (
				<ChannelCard
					key={item.id + '-' + item.version}
					item={item}
					act={act}
					writable={writable}
				/>
			))}
			{queue.data?.map((job) => (
				<ReceiptCard key={job.id + '-' + job.version} job={job} act={act} />
			))}
		</details>
	);
}

function ChannelCard({
	item,
	act,
	writable,
}: {
	item: ChannelRequest;
	act: Action;
	writable: boolean;
}) {
	const { t } = useTranslation();
	const [root, setRoot] = useState(item.progress?.id ?? '');
	const [text, setText] = useState('');
	const path = '/requests/' + item.id;
	return (
		<div className={section}>
			<strong>
				{[item.provider, item.organization, item.resource, item.thread].join(' / ')}
			</strong>
			<p className="whitespace-pre-wrap">{item.text}</p>
			<code>
				{item.state} · {item.progress?.id} {item.progress?.state}
			</code>
			{writable && ['incoming', 'updated'].includes(item.state) && (
				<>
					<label>
						{t('collab.linkRoot')}
						<input
							className={field}
							value={root}
							onChange={(e) => setRoot(e.target.value)}
						/>
					</label>
					<Button
						disabled={!root.trim()}
						onClick={() =>
							act(path + '/link', { version: item.version, root: root.trim() })
						}
					>
						{t('collab.linkTask')}
					</Button>
				</>
			)}
			{writable &&
				item.actions.length > 0 &&
				item.state === 'linked' &&
				item.progress?.state === 'succeeded' && (
					<>
						<label>
							{t(item.provider === 'linear' ? 'collab.stateId' : 'collab.publicText')}
							<textarea
								className={field}
								maxLength={4000}
								value={text}
								onChange={(e) => setText(e.target.value)}
							/>
						</label>
						{item.actions.map((action) => (
							<Button
								key={action}
								disabled={!text.trim()}
								onClick={() =>
									act(path + '/approve', {
										version: item.version,
										action,
										thread: item.thread,
										text: text.trim(),
									})
								}
							>
								{t('collab.allowReply')} · {action}
							</Button>
						))}
					</>
				)}
		</div>
	);
}

function ReceiptCard({ job, act }: { job: Outbound; act: Action }) {
	const { t } = useTranslation();
	const [reference, setReference] = useState('');
	return (
		<div className={section}>
			<strong>
				{job.provider} · {job.state}
			</strong>
			<code>
				{job.root} / {job.request} / {job.id} · v{job.version}
			</code>
			{job.receipt && <code>{job.receipt}</code>}
			{['unknown', 'claimed'].includes(job.state) && (
				<>
					<label>
						{t('collab.receiptProof')}
						<input
							className={field}
							maxLength={160}
							value={reference}
							onChange={(e) => setReference(e.target.value)}
						/>
					</label>
					{['delivered', 'refused'].map((status) => (
						<Button
							key={status}
							variant="outline"
							disabled={!reference.trim()}
							onClick={() =>
								act('/outbound/' + job.id + '/receipt', {
									version: job.version,
									status,
									reference: reference.trim(),
								})
							}
						>
							{t('collab.receipt_' + status)}
						</Button>
					))}
				</>
			)}
		</div>
	);
}
