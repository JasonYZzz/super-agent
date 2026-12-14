import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Workflow, ArrowUpRight, CalendarClock } from 'lucide-react';
import { useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';

import {
	groupKey,
	requestId,
	roomPath,
	errorLabel,
	useCollaboration,
	type Extensions,
	type Group,
	type Post,
} from './data';
import { client } from '@/api/client';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { useTranslation } from '@/i18n/useI18n';

type Binding = {
	id: string;
	room: string;
	state: string;
	version: number;
	kind: string;
	due?: number;
	expires?: number;
	available: boolean;
	online: boolean;
	agent: string;
	member: string;
	guest?: string;
	config: {
		title: string;
		provider?: string;
		resource?: string;
		organization?: string;
		capabilities?: string[];
		ask?: boolean;
		download?: boolean;
		scope?: string;
		zone?: string;
		text?: string;
		device?: string;
	};
};
type Entry = {
	id: string;
	post?: string;
	state: string;
	turn_state?: string;
	created: number;
	data: {
		source?: string;
		actor?: string;
		thread?: string;
		reason?: string;
		reply?: string;
		action?: string;
		text?: string;
		recipient?: string;
		error?: string;
		result?: string;
		receipt?: string;
		suggestion?: string;
		evidence?: string;
	};
};
type History = {
	events: Entry[];
	audit: { id: string; action: string; actor: string; created: number }[];
};
const field = 'w-full min-w-0 rounded-lg border bg-background p-2 text-sm';
const box = 'grid min-w-0 gap-3 rounded-xl border p-4 text-sm [overflow-wrap:anywhere]';
const base = '/workbench';
const date = (v: number, zone?: string) =>
	new Date(v * 1000).toLocaleString(undefined, { timeZone: zone });
function useBindings(active: boolean, room?: string, agent?: string) {
	return useQuery({
		queryKey: [...groupKey(), 'links', room, agent],
		enabled: active,
		queryFn: () =>
			client.get<Binding[]>(base + '/links', {
				...(room ? { room_id: room } : {}),
				...(agent ? { agent } : {}),
			}),
		refetchInterval: active ? 8000 : false,
	});
}

function useOperation() {
	const [busy, setBusy] = useState(false);
	const cache = useQueryClient();
	const attempt = useRef({ key: '', id: '' });
	async function run(path: string, body: Record<string, unknown> = {}, patch = false) {
		setBusy(true);
		try {
			const key = JSON.stringify([path, body]);
			if (attempt.current.key !== key) attempt.current = { key, id: requestId() };
			const payload = { ...body, request_id: attempt.current.id };
			if (patch) await client.patch(path, payload);
			else await client.post(path, payload);
			attempt.current.key = '';
			await cache.invalidateQueries({ queryKey: groupKey() });
			return true;
		} catch (e) {
			toast.error(errorLabel(e));
			return false;
		} finally {
			setBusy(false);
		}
	}
	return { busy, run };
}

export function Operations({ g, source, close }: { g: Group; source?: Post; close: () => void }) {
	const { t } = useTranslation();
	const caps = useCollaboration();
	const feature = caps?.extensions;
	const links = useBindings(true, g.id);
	const [mode, setMode] = useState('history');
	if (!feature) return null;
	const writable = caps.groups === 'on' && !g.archived;
	const modes = [
		'history',
		...(writable
			? [
					...(feature.admin && feature.automations ? ['schedule', 'watch'] : []),
					...(feature.sharing ? ['share'] : []),
					...(feature.admin && feature.connectors.length ? ['channel'] : []),
					...(feature.admin && feature.remote ? ['device', 'inbox'] : []),
				]
			: []),
	];
	return (
		<Dialog
			open
			onOpenChange={(v) => {
				if (!v) close();
			}}
		>
			<DialogContent
				aria-describedby={undefined}
				className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl"
			>
				<DialogTitle className="pr-6 break-words">
					{t('groups.operations')} · {g.name}
					{source && ' #' + source.seq}
				</DialogTitle>
				<div className="flex flex-wrap gap-1">
					{modes.map((m) => (
						<Button
							key={m}
							size="sm"
							variant={mode === m ? 'default' : 'outline'}
							onClick={() => setMode(m)}
						>
							{t('groups.op_' + m)}
						</Button>
					))}
				</div>
				{feature.automations && !feature.scheduler && (
					<p className="text-xs text-muted-foreground">{t('groups.noScheduler')}</p>
				)}
				{mode === 'history' ? (
					<div className="grid min-w-0 gap-3">
						{links.isLoading
							? t('desk.loading')
							: links.error
								? errorLabel(links.error)
								: !links.data?.length && (
										<p className="text-sm text-muted-foreground">
											{t('groups.noLinks')}
										</p>
									)}
						{source && writable && feature.admin && feature.remote && (
							<RemoteAsk
								source={source}
								g={g}
								links={(links.data ?? []).filter(
									(l) => l.kind === 'device' && l.state === 'active',
								)}
							/>
						)}
						{links.data?.map((l) => (
							<BindingView key={l.id} l={l} source={source} write={writable} />
						))}
					</div>
				) : (
					<Create
						key={mode}
						mode={mode}
						g={g}
						features={feature}
						source={source}
						done={() => setMode('history')}
					/>
				)}
			</DialogContent>
		</Dialog>
	);
}

export function OperationsButton({ open }: { open: () => void }) {
	const { t } = useTranslation();
	return (
		<Button
			size="icon"
			variant="ghost"
			title={t('groups.operations')}
			aria-label={t('groups.operations')}
			onClick={open}
		>
			<Workflow />
		</Button>
	);
}

function Create({
	g,
	features,
	mode,
	source,
	done,
}: {
	g: Group;
	features: Extensions;
	mode: string;
	source?: Post;
	done: () => void;
}) {
	const { t } = useTranslation();
	const [frequency, setFrequency] = useState('daily');
	const [provider, setProvider] = useState(features.connectors[0]);
	const [preview, setPreview] = useState<string[]>([]);
	const { run, busy } = useOperation();
	const planned = mode === 'schedule' || mode === 'watch';
	const form = useRef<HTMLFormElement>(null);
	function input(name: string, label: string, value = '', type = 'text') {
		return (
			<label>
				{t('groups.' + label)}
				<input name={name} type={type} required defaultValue={value} className={field} />
			</label>
		);
	}
	async function submit(check: boolean) {
		const node = form.current!;
		if (!node.reportValidity()) return;
		const f = new FormData(node);
		const data = Object.fromEntries(f);
		let url = roomPath(g.id);
		let body: Record<string, unknown> = { ...data, revision: g.revision };
		if (planned) {
			const [hour, minute] = String(data.at).split(':').map(Number);
			delete body.at;
			body = { ...body, kind: mode, hour, minute, source_post: source?.id };
			if (check) {
				try {
					const r = await client.post<{ next: number[] }>(base + '/plans/preview', {
						...body,
						request_id: requestId(),
					});
					setPreview(r.next.map((v) => date(v, String(data.zone))));
				} catch (e) {
					toast.error(errorLabel(e));
				}
				return;
			}
			url += '/plans';
		} else if (mode === 'share') {
			url += '/invitations';
			body = {
				...body,
				ask: f.has('ask'),
				download: f.has('download'),
				approval: f.has('approval'),
			};
		} else if (mode === 'channel') {
			url += '/channels';
			body = {
				...body,
				actors: String(data.actors)
					.split(',')
					.map((s) => s.trim()),
				capabilities: f.getAll('capabilities'),
				allow_requests: f.has('allow_requests'),
			};
		} else if (mode === 'device') {
			url += '/devices';
			try {
				const { protocol, device, bot, home, proof } = JSON.parse(String(data.identity));
				body = {
					revision: g.revision,
					member_id: data.member_id,
					name: data.name,
					protocol,
					device,
					bot,
					home,
					proof,
				};
			} catch {
				toast.error(t('groups.device_mismatch'));
				return;
			}
		} else url += '/peer-inbox';
		if (await run(url, body)) done();
	}
	return (
		<form
			ref={form}
			onChange={() => setPreview([])}
			onSubmit={(e) => {
				e.preventDefault();
				void submit(false);
			}}
			className={box}
		>
			<label>
				{t('groups.responsible')}
				<select className={field} name="member_id" required>
					{g.members.map((m) => (
						<option disabled={m.paused} key={m.id} value={m.id}>
							{m.name}
						</option>
					))}
				</select>
			</label>
			{planned && (
				<>
					{input('title', 'planTitle')}
					<label>
						{t(mode === 'watch' ? 'groups.watchText' : 'groups.planText')}
						<textarea
							className={field}
							required
							name="text"
							defaultValue={mode === 'schedule' ? source?.text : ''}
						/>
					</label>
					<div className="grid grid-cols-2 gap-3">
						<label>
							{t('groups.frequency')}
							<select
								name="frequency"
								value={frequency}
								onChange={(e) => setFrequency(e.target.value)}
								className={field}
							>
								{['hourly', 'daily', 'weekdays', 'weekly', 'cron', 'rrule'].map(
									(v) => (
										<option key={v} value={v}>
											{t('groups.' + v)}
										</option>
									),
								)}
							</select>
						</label>
						{input('at', 'at', '09:00', 'time')}
						{input('zone', 'zone', Intl.DateTimeFormat().resolvedOptions().timeZone)}
						{frequency === 'weekly' && (
							<label>
								{t('groups.weekday')}
								<select className={field} name="weekday">
									{[0, 1, 2, 3, 4, 5, 6].map((n) => (
										<option value={n} key={n}>
											{n + 1}
										</option>
									))}
								</select>
							</label>
						)}
						{['cron', 'rrule'].includes(frequency) &&
							input(
								'rule',
								'rule',
								frequency === 'cron' ? '0 9 * * 1-5' : 'FREQ=WEEKLY;BYDAY=MO',
							)}
						<label>
							{t('groups.catchup')}
							<select name="catch_up" className={field}>
								<option value="latest">{t('groups.latest')}</option>
								<option value="skip">{t('groups.skipRun')}</option>
							</select>
						</label>
						<label>
							{t('groups.overlap')}
							<select name="overlap" className={field}>
								<option value="skip">{t('groups.skipRun')}</option>
								<option value="queue">{t('groups.enqueue')}</option>
							</select>
						</label>
						{mode === 'watch' && (
							<>
								{input('work_start', 'workStart', '9', 'number')}
								{input('work_end', 'workEnd', '18', 'number')}
								{input('scan_limit', 'scanLimit', '20', 'number')}
							</>
						)}
					</div>
					{preview.length > 0 && (
						<div className="rounded-lg bg-muted p-3 text-xs">
							{t('groups.nextThree')}
							<ol>
								{preview.map((s) => (
									<li key={s}>{s}</li>
								))}
							</ol>
						</div>
					)}
				</>
			)}
			{mode === 'share' && (
				<>
					<p>{t('groups.shareBoundary')}</p>
					{input('guest', 'guestId')}
					{input('hours', 'grantHours', '24', 'number')}
					<label>
						{t('groups.scope')}
						<select name="scope" className={field}>
							<option value="room">{t('groups.roomScope')}</option>
							<option value="bot">{t('groups.botScope')}</option>
						</select>
					</label>
					{['ask', 'download', 'approval'].map((k) => (
						<label key={k}>
							<input type="checkbox" name={k} /> {t('groups.perm_' + k)}
						</label>
					))}
				</>
			)}
			{mode === 'channel' && (
				<>
					<label>
						{t('groups.op_channel')}
						<select
							name="provider"
							className={field}
							value={provider}
							onChange={(e) => setProvider(e.target.value)}
						>
							{features.connectors.map((p) => (
								<option key={p}>{p}</option>
							))}
						</select>
					</label>
					<p className="text-xs text-muted-foreground">{t('groups.channelNote')}</p>
					{input('organization', 'orgId')}
					{input('resource', 'resourceId')}
					{input('handle', 'handle')}
					{input('actors', 'actors')}
					{provider === 'slack' && (
						<label>
							<input type="checkbox" name="allow_requests" />{' '}
							{t('groups.accessRequest')}
						</label>
					)}
					{(provider === 'google' ? ['search', 'read', 'draft', 'send'] : ['reply']).map(
						(k) => (
							<label key={k}>
								<input name="capabilities" type="checkbox" value={k} />{' '}
								{t('groups.perm_' + k)}
							</label>
						),
					)}
				</>
			)}
			{mode === 'device' && (
				<>
					{input('name', 'remoteName')}
					<label>
						{t('groups.pairIdentity')}
						<textarea className={field} required name="identity" />
					</label>
				</>
			)}
			{mode === 'inbox' && (
				<>
					<p>{t('groups.peerNote')}</p>
					{input('device', 'deviceId')}
				</>
			)}
			<div className="flex flex-wrap justify-end gap-2">
				{planned && (
					<Button type="button" variant="outline" onClick={() => void submit(true)}>
						{t('groups.nextThree')}
					</Button>
				)}
				<Button type="submit" disabled={busy}>
					{t(planned ? 'groups.saveDraft' : 'groups.save')}
				</Button>
			</div>
		</form>
	);
}

function BindingView({ l, source, write }: { l: Binding; source?: Post; write: boolean }) {
	const { t } = useTranslation();
	const [expanded, setExpanded] = useState(false);
	const { run, busy } = useOperation();
	const path = base + '/links/' + l.id;
	const active = l.available && l.state === 'active';
	const [offset, setOffset] = useState(0);
	const history = useQuery({
		queryKey: [...groupKey(), 'history', l.id, offset],
		enabled: expanded,
		queryFn: () => client.get<History>(path + '/history?offset=' + offset),
		refetchInterval: expanded ? 4000 : false,
	});
	const actions =
		l.state === 'requested'
			? ['approve', 'reject']
			: l.state === 'active'
				? ['pause']
				: ['paused', 'draft'].includes(l.state)
					? ['activate']
					: [];
	const [confirm, setConfirm] = useState(false);
	const [receipts, setReceipts] = useState<Record<string, string>>({});
	const channel = base + '/channels/' + l.id;
	const [tool, setTool] = useState('');
	async function copy(e: FormEvent<HTMLFormElement>) {
		e.preventDefault();
		const f = new FormData(e.currentTarget);
		if (
			await run(path + '/copy', {
				version: l.version,
				post_id: source?.id,
				files: f.getAll('files'),
			})
		)
			toast.success(t('groups.shared'));
	}
	return (
		<section className={box}>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<strong>{l.config.title}</strong>
				<span className="text-xs text-muted-foreground">
					{t('groups.op_' + l.kind)} ·{' '}
					{t('groups.ext_' + l.state, { defaultValue: l.state })}
					{!l.available && ' · ' + t('groups.ext_disabled')}
					{l.kind === 'device' &&
						' · ' + t(l.online ? 'groups.online' : 'groups.offline')}
				</span>
			</div>
			{l.config.text && <p className="line-clamp-3 whitespace-pre-wrap">{l.config.text}</p>}
			{l.guest && (
				<p className="text-xs">
					{l.guest} · {l.config.scope} · {l.config.ask && t('groups.perm_ask')}{' '}
					{l.config.download && t('groups.perm_download')}
				</p>
			)}
			{l.config.organization && (
				<p>
					{l.config.organization} · {l.config.capabilities?.join(', ')}
				</p>
			)}
			{l.due && (
				<div className="text-xs">
					{t('groups.nextDue')} · {date(l.due, l.config.zone)} {l.config.zone}
				</div>
			)}
			{l.expires && (
				<div className="text-xs">
					{t('groups.expiresAt')} · {date(l.expires)}
				</div>
			)}
			{['channel', 'device', 'inbox'].includes(l.kind) && (
				<code className="select-all text-xs">ID · {l.id}</code>
			)}
			<div className="flex flex-wrap gap-2">
				{write &&
					actions.map((a) => (
						<Button
							key={a}
							size="sm"
							variant="outline"
							disabled={busy || (!l.available && a === 'activate')}
							onClick={() => void run(path, { version: l.version, action: a }, true)}
						>
							{t('groups.act_' + a)}
						</Button>
					))}
				{write && active && ['schedule', 'watch'].includes(l.kind) && (
					<Button
						size="sm"
						disabled={busy}
						onClick={async () => {
							if (
								await run(base + '/plans/' + l.id + '/fire', { version: l.version })
							)
								setExpanded(true);
						}}
					>
						{t('groups.fire')}
					</Button>
				)}
				<Button size="sm" variant="ghost" onClick={() => setExpanded(!expanded)}>
					{t('groups.events')}
				</Button>
				{!['revoked', 'rejected', 'expired'].includes(l.state) && (
					<Button
						size="sm"
						variant="ghost"
						className="text-destructive"
						disabled={busy}
						onClick={() => {
							if (confirm)
								void run(path, { version: l.version, action: 'revoke' }, true);
							else setConfirm(true);
						}}
					>
						{t(confirm ? 'groups.confirmRevoke' : 'groups.revoke')}
					</Button>
				)}
			</div>
			{write && active && l.kind === 'share' && l.config.scope === 'room' && source && (
				<form onSubmit={copy} className="grid gap-2">
					<p className="whitespace-pre-wrap">{source.text}</p>
					{l.config.download &&
						source.assets.map((f) => (
							<label key={f.id}>
								<input type="checkbox" name="files" value={f.id} /> {f.name}
							</label>
						))}
					<Button disabled={busy}>{t('groups.shareCopy')}</Button>
				</form>
			)}
			{write && active && l.config.provider === 'google' && (
				<form
					className="grid gap-2"
					onSubmit={async (e) => {
						e.preventDefault();
						const f = new FormData(e.currentTarget);
						if (
							await run(channel + '/tools', {
								action: tool,
								resource: l.config.resource,
								recipient: tool === 'draft' ? l.config.resource : '',
								text: f.get('text') ?? '',
							})
						)
							setExpanded(true);
					}}
				>
					<select
						required
						value={tool}
						onChange={(e) => setTool(e.target.value)}
						className={field}
					>
						<option value="">{t('groups.selectTool')}</option>
						{l.config.capabilities?.map((c) => (
							<option value={c} key={c}>
								{t('groups.perm_' + c)}
							</option>
						))}
					</select>
					{['draft', 'search'].includes(tool) && (
						<textarea name="text" required className={field} />
					)}
					<Button size="sm" disabled={!tool || busy}>
						{t('groups.proposeTool')}
					</Button>
				</form>
			)}
			{expanded && (
				<div className="grid min-w-0 gap-3 text-xs">
					{history.error && errorLabel(history.error)}
					{history.data?.events.map((e) => {
						const receipt = receipts[e.id] ?? '';
						const choices =
							e.state === 'approval' || e.state === 'access_request'
								? ['approve', 'reject']
								: e.state === 'unknown'
									? ['confirm_sent', 'confirm_failed']
									: e.state === 'dead' || (e.state === 'failed' && e.data.action)
										? ['retry']
										: e.state === 'proposed'
											? ['accept', 'dismiss']
											: [];
						return (
							<div className="grid min-w-0 gap-1 border-t pt-2" key={e.id}>
								<span>
									{date(e.created)} ·{' '}
									{t('groups.ext_' + e.state, { defaultValue: e.state })}{' '}
									{e.turn_state &&
										e.turn_state !== e.state &&
										t('groups.' + e.turn_state, { defaultValue: e.turn_state })}
								</span>
								{e.data.reason && (
									<span>
										{t('groups.trigger_' + e.data.reason, {
											defaultValue: e.data.reason,
										})}
									</span>
								)}
								{e.data.actor && (
									<span>
										{e.data.actor} · {e.data.thread}
									</span>
								)}
								{e.data.action && (
									<strong>
										{t('groups.perm_' + e.data.action)} · {l.config.resource}{' '}
										{e.data.recipient}
									</strong>
								)}
								{e.data.source && <p>{e.data.source}</p>}
								{e.data.text && (
									<p className="whitespace-pre-wrap">{e.data.text}</p>
								)}
								{e.data.reply && (
									<p className="whitespace-pre-wrap rounded-md bg-muted p-2">
										{e.data.reply}
									</p>
								)}
								{e.data.suggestion && (
									<p>
										{e.data.evidence} · {e.data.suggestion}
									</p>
								)}
								{(e.data.error || e.data.result || e.data.receipt) && (
									<p>{e.data.error || e.data.result || e.data.receipt}</p>
								)}
								{e.post && (
									<Link
										className="flex items-center text-primary"
										to={'/groups/' + l.room + '?post=' + e.post}
									>
										{t('groups.source')}
										<ArrowUpRight size={14} />
									</Link>
								)}
								{e.state === 'unknown' && (
									<input
										placeholder={t('groups.evidence')}
										className={field}
										value={receipt}
										onChange={(v) =>
											setReceipts({ ...receipts, [e.id]: v.target.value })
										}
									/>
								)}
								<div className="flex flex-wrap gap-2">
									{write &&
										choices.map((a) => (
											<Button
												variant="outline"
												size="sm"
												key={a}
												disabled={
													busy ||
													(e.state === 'unknown' && !receipt.trim())
												}
												onClick={() =>
													void (l.kind === 'watch'
														? run(
																base +
																	'/suggestions/' +
																	e.id +
																	'/' +
																	a,
															)
														: run(channel + '/events/' + e.id, {
																action: a,
																receipt,
															}))
												}
											>
												{t('groups.act_' + a)}
											</Button>
										))}
								</div>
							</div>
						);
					})}
					{(offset > 0 || history.data?.events.length === 50) && (
						<div className="flex gap-2">
							<Button
								size="sm"
								variant="outline"
								disabled={!offset}
								onClick={() => setOffset(offset - 50)}
							>
								{t('groups.newer')}
							</Button>
							<Button
								size="sm"
								variant="outline"
								disabled={history.data?.events.length !== 50}
								onClick={() => setOffset(offset + 50)}
							>
								{t('groups.older')}
							</Button>
						</div>
					)}
					{history.data?.audit.map((a) => (
						<span className="text-muted-foreground" key={a.id}>
							{date(a.created)} ·{' '}
							{t('groups.ext_' + a.action, { defaultValue: a.action })} ·{' '}
							{a.actor.slice(0, 12)}
						</span>
					))}
				</div>
			)}
		</section>
	);
}

function RemoteAsk({ g, source, links }: { g: Group; source: Post; links: Binding[] }) {
	const { t } = useTranslation();
	const cache = useQueryClient();
	const [preview, setPreview] = useState<{
		preview: string;
		text: string;
		targets: { name: string }[];
		devices: string[];
		request_id: string;
	} | null>(null);
	const [busy, setBusy] = useState(false);
	const [selected, setSelected] = useState<string[]>([]);
	if (!links.length) return null;
	async function go(e: FormEvent<HTMLFormElement>) {
		e.preventDefault();
		const f = new FormData(e.currentTarget);
		const data = {
			devices: f.getAll('devices').map(String),
			text: String(f.get('text')),
			revision: g.revision,
			post_id: source.id,
			request_id: preview?.request_id ?? requestId(),
		};
		const url = roomPath(g.id) + '/remote/';
		setBusy(true);
		try {
			if (!preview) {
				const r = await client.post<{ preview: string; targets: { name: string }[] }>(
					url + 'preview',
					data,
				);
				setPreview({ ...data, ...r });
			} else {
				await client.post(url + 'send', { ...data, preview: preview.preview });
				setPreview(null);
				await cache.invalidateQueries({ queryKey: groupKey() });
				toast.success(t('groups.ext_pending'));
			}
		} catch (e) {
			toast.error(errorLabel(e));
		} finally {
			setBusy(false);
		}
	}
	return (
		<form onSubmit={go} onChange={() => setPreview(null)} className={box}>
			<strong>{t('groups.remoteAsk')}</strong>
			<p>{t('groups.remoteBoundary')}</p>
			{links.length > 1 && links.length <= 8 && (
				<label>
					<input
						type="checkbox"
						checked={links.every((l) => selected.includes(l.id))}
						onChange={(e) =>
							setSelected(e.target.checked ? links.map((l) => l.id) : [])
						}
					/>{' '}
					{t('groups.allRemote')}
				</label>
			)}
			{links.map((l) => (
				<label key={l.id}>
					<input
						type="checkbox"
						name="devices"
						value={l.id}
						disabled={!selected.includes(l.id) && selected.length >= 8}
						checked={selected.includes(l.id)}
						onChange={(e) =>
							setSelected(
								e.target.checked
									? [...selected, l.id]
									: selected.filter((id) => id !== l.id),
							)
						}
					/>{' '}
					@{l.config.title}
				</label>
			))}
			<textarea
				className={field}
				name="text"
				maxLength={4000}
				required
				placeholder={t('groups.remoteAsk')}
			/>
			{preview && (
				<p className="rounded-lg bg-muted p-2 whitespace-pre-wrap">
					{preview.targets.map((x) => x.name).join(' · ')}
					<br />
					{preview.text}
				</p>
			)}
			<Button disabled={busy || !links.some((l) => selected.includes(l.id))}>
				{t(preview ? 'groups.confirmRemote' : 'groups.previewRemote')}
			</Button>
		</form>
	);
}

export function RemoteReplies({ p, write }: { p: Post; write: boolean }) {
	const { t } = useTranslation();
	const { busy, run } = useOperation();
	return (
		<>
			{p.remote?.map((r) => (
				<div
					key={r.id}
					className="mt-2 grid gap-1 rounded-xl border p-3 whitespace-pre-wrap [overflow-wrap:anywhere]"
				>
					<strong>
						{r.name} · {t('groups.ext_' + r.state, { defaultValue: r.state })}
					</strong>
					<span className="text-muted-foreground">{r.text}</span>
					{r.answer && <p>{r.answer}</p>}
					{write && ['accepted', 'pending'].includes(r.state) && (
						<button
							disabled={busy}
							className="text-left text-xs underline"
							onClick={() =>
								void run(base + '/devices/' + r.link + '/cancel/' + r.id)
							}
						>
							{t('groups.cancelRemote')}
						</button>
					)}
				</div>
			))}
		</>
	);
}

export function BotLinks({ agent, plans = false }: { agent?: string; plans?: boolean }) {
	const { t } = useTranslation();
	const caps = useCollaboration();
	const active = !!caps?.extensions && caps.groups !== 'off';
	const list = useBindings(active, undefined, agent);
	const rows = list.data?.filter((l) => !plans || ['schedule', 'watch'].includes(l.kind));
	if (!active || !rows?.length) return null;
	return (
		<details className="rounded-xl border p-3">
			<summary className="cursor-pointer text-sm font-medium">
				<CalendarClock size={16} className="mr-2 inline" />
				{t('groups.operations')} · {rows.length}
			</summary>
			<div className="mt-2 grid gap-2">
				{rows.map((l) => (
					<BindingView key={l.id} l={l} write={caps?.groups === 'on'} />
				))}
			</div>
		</details>
	);
}

type Share = {
	id: string;
	title: string;
	version: number;
	state: string;
	scope: string;
	owner: string;
	ask: boolean;
	approval: boolean;
	expires: number;
};
type Message = {
	id: string;
	text: string;
	answer?: string;
	state: string;
	files: { id: string; name: string }[];
};
function Conversation({ s }: { s: Share }) {
	const { t } = useTranslation();
	const { busy, run } = useOperation();
	const path = base + '/invitations/' + s.id;
	const [query, setQuery] = useState('');
	const [value, setValue] = useState('');
	const messages = useQuery({
		queryKey: [...groupKey(), 'guest', s.id, s.version, query],
		queryFn: () => client.get<Message[]>(path + '/messages', { q: query }),
		gcTime: 0,
		retry: false,
		refetchInterval: 2500,
	});
	async function download(id: string, f: { id: string; name: string }) {
		try {
			const blob = await (await client.stream(path + '/files/' + id + '/' + f.id)).blob();
			const a = document.createElement('a');
			a.href = URL.createObjectURL(blob);
			a.download = f.name;
			a.click();
			setTimeout(() => URL.revokeObjectURL(a.href), 1000);
		} catch (e) {
			toast.error(errorLabel(e));
		}
	}
	if (messages.error) return <p>{t('groups.access_revoked')}</p>;
	return (
		<>
			<input
				className={field}
				placeholder={t('groups.search')}
				value={query}
				onChange={(e) => setQuery(e.target.value)}
			/>
			{messages.data?.map((m) => (
				<div key={m.id} className="space-y-2 border-t pt-2 whitespace-pre-wrap">
					<p>{m.text}</p>
					{m.files.map((f) => (
						<button
							key={f.id}
							onClick={() => void download(m.id, f)}
							className="underline"
						>
							{f.name}
						</button>
					))}
					<p className="text-muted-foreground">
						{m.answer ?? t('groups.' + m.state, { defaultValue: m.state })}
					</p>
				</div>
			))}
			{s.ask && (
				<form
					className="grid gap-1"
					onSubmit={async (e) => {
						e.preventDefault();
						if (await run(path + '/ask', { version: s.version, text: value }))
							setValue('');
					}}
				>
					<textarea
						className={field}
						required
						value={value}
						onChange={(e) => setValue(e.target.value)}
						placeholder={t('groups.askGuest')}
					/>
					<Button size="sm" disabled={busy}>
						{t('groups.send')}
					</Button>
				</form>
			)}
		</>
	);
}

export function Invitations() {
	const { t } = useTranslation();
	const caps = useCollaboration();
	const { busy, run } = useOperation();
	const [open, setOpen] = useState(false);
	const enabled = caps?.groups === 'on' && caps.extensions?.sharing;
	const inbox = useQuery({
		queryKey: [...groupKey(), 'invitations'],
		enabled: !!enabled && open,
		queryFn: () =>
			client.get<{ identity: string; invitations: Share[] }>(base + '/invitations'),
		gcTime: 0,
		retry: false,
		refetchInterval: open ? 4000 : false,
	});
	if (!enabled) return null;
	return (
		<Dialog open={open} onOpenChange={setOpen}>
			<Button variant="outline" className="mb-3 w-full" onClick={() => setOpen(true)}>
				{t('groups.invitations')}
			</Button>
			<DialogContent aria-describedby={undefined} className="max-h-[90dvh] overflow-y-auto">
				<DialogTitle>{t('groups.invitations')}</DialogTitle>
				{inbox.error
					? errorLabel(inbox.error)
					: inbox.data && (
							<>
								<div className="text-xs text-muted-foreground">
									{t('groups.myId')}
									<code className="block select-all break-all">
										{inbox.data.identity}
									</code>
								</div>
								{inbox.data.invitations.map((s) => (
									<section className={box} key={s.id + s.version}>
										<strong>
											{s.title} · {s.scope} · {t('groups.ext_' + s.state)}
										</strong>
										<p className="text-xs">
											{s.owner} · {date(s.expires)}
										</p>
										{s.state === 'active' && <Conversation s={s} />}
										<div className="flex gap-2">
											{(s.state === 'invited'
												? ['accept', 'reject']
												: ['leave']
											).map((decision) => (
												<Button
													variant="outline"
													size="sm"
													disabled={busy}
													key={decision}
													onClick={() =>
														void run(
															base +
																'/invitations/' +
																s.id +
																'/decision',
															{ version: s.version, decision },
														)
													}
												>
													{t(
														decision === 'accept' && s.approval
															? 'groups.requestAccess'
															: 'groups.act_' + decision,
													)}
												</Button>
											))}
										</div>
									</section>
								))}
							</>
						)}
			</DialogContent>
		</Dialog>
	);
}
