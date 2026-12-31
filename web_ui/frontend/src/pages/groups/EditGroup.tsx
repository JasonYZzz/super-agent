import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useRef, useState } from 'react';
import { useNavigate, Link } from 'react-router-dom';

import {
	useRoleDefaults,
	useCollaboration,
	groupKey,
	groups,
	requestId,
	errorLabel,
	type Group,
} from './data';
import type { ChatModelConfig } from '@/api';
import { client } from '@/api/client';
import { assistantScope } from '@/api/runs';
import { BotAvatar } from '@/components/form/BotAvatar';
import { DeskModel } from '@/components/select/DeskModel';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { useAgents } from '@/hooks/useAgents';
import { useWorkbenchDefaults } from '@/hooks/useWorkbenchDefaults';
import { useTranslation } from '@/i18n/useI18n';

type Team = {
	id: string;
	leader_agent_id: string;
	data: { name: string; members?: { agent_id: string }[]; member_ids?: string[] };
};
const input = 'w-full rounded-lg border px-3 py-2 bg-background min-w-0';
export function EditGroup({ group: g, close }: { group?: Group; close: () => void }) {
	const { t } = useTranslation();
	const { agents } = useAgents();
	const features = useCollaboration();
	const profiles = useRoleDefaults();
	const cache = useQueryClient();
	const navigate = useNavigate();
	const teams = useQuery({
		enabled: !g,
		queryKey: ['copyTeams', ...assistantScope()],
		queryFn: () => client.get<Team[]>('/workbench/teams'),
	});
	const defaults = useWorkbenchDefaults();
	const [model, setModel] = useState<ChatModelConfig | null>(defaults.model);
	const [models, setModels] = useState<Record<string, ChatModelConfig | null>>(
		Object.fromEntries(g?.members.map((m) => [m.agent_id, m.model]) ?? []),
	);
	const [name, setName] = useState(g?.name ?? '');
	const [description, setDescription] = useState(g?.description ?? '');
	const [position, setPosition] = useState(g?.position ?? 0);
	const [ids, setIds] = useState(g?.members.map((m) => m.agent_id) ?? []);
	const [paused, setPaused] = useState(
		g?.members.filter((m) => m.paused).map((m) => m.agent_id) ?? [],
	);
	const [mode, setMode] = useState<string>(g?.mode ?? 'bot');
	const [relay, setRelay] = useState(!!g?.relay);
	const [primary, setPrimary] = useState(g?.default ?? '');
	const [error, setError] = useState('');
	const [busy, setBusy] = useState(false);
	const last = useRef({ key: '', id: '' });
	const choices = agents.filter((a) => a.editable && a.data.chat_config.invite_config.invitable);
	const label = (id: string) =>
		agents.find((a) => a.id === id)?.data.name ??
		g?.members.find((m) => m.agent_id === id)?.name ??
		id;
	function choose(next: string[]) {
		setIds(next);
		if (!next.includes(primary)) {
			if (primary && g) setMode('mentions');
			setPrimary(next[0] ?? '');
		}
	}
	const invalid =
		!name.trim() ||
		ids.length < (g ? 1 : 2) ||
		ids.length > 32 ||
		ids.some((id) => !choices.some((a) => a.id === id) || !(models[id] ?? model));
	async function save(archive = false) {
		if (busy) return;
		const config = {
			name: name.trim(),
			description,
			mode,
			...(features?.collaboration ? { relay } : {}),
			position,
			default: mode === 'bot' ? primary || ids[0] : null,
			revision: g?.revision ?? 0,
			members: ids.map((agent_id) => ({
				agent_id,
				model: models[agent_id] ?? model,
				inherit: !!features?.multi_bot?.write && !models[agent_id],
				paused: paused.includes(agent_id),
			})),
			archived: archive,
		};
		const key = JSON.stringify(archive ? g : config);
		if (last.current.key !== key) last.current = { key, id: requestId() };
		const body = { ...config, request_id: last.current.id };
		setBusy(true);
		try {
			const result =
				archive && g
					? await client.delete<Group>(groups + '/' + g.id, {
							request_id: body.request_id,
							revision: String(g.revision),
						})
					: g
						? await client.patch<Group>(groups + '/' + g.id, body, undefined, {
								silent: true,
							})
						: await client.post<Group>(groups, body, undefined, { silent: true });
			await cache.invalidateQueries({ queryKey: groupKey() });
			close();
			navigate('/groups/' + result.id);
		} catch (e) {
			setError(errorLabel(e));
		} finally {
			setBusy(false);
		}
	}
	return (
		<Dialog
			open
			onOpenChange={(v) => {
				if (!v && !busy) close();
			}}
		>
			<DialogContent aria-describedby={undefined} className="max-h-[90dvh] overflow-y-auto">
				<DialogTitle>{t(g ? 'groups.configure' : 'groups.create')}</DialogTitle>
				<div className="grid min-w-0 gap-4 text-sm">
					{!g && !!teams.data?.length && (
						<label>
							{t('groups.copy')}
							<select
								className={input}
								value=""
								onChange={(e) => {
									const item = teams.data?.find(
										(team) => team.id === e.target.value,
									);
									if (!item) return;
									setName(item.data.name);
									const list = [
										item.leader_agent_id,
										...(item.data.members?.map((m) => m.agent_id) ??
											item.data.member_ids ??
											[]),
									];
									choose([...new Set(list)]);
									setError('');
								}}
							>
								<option value="">{t('groups.copyHint')}</option>
								{teams.data.map((team) => (
									<option key={team.id} value={team.id}>
										{team.data.name}
									</option>
								))}
							</select>
						</label>
					)}
					<label>
						{t('groups.name')}
						<input
							className={input}
							maxLength={100}
							value={name}
							onChange={(e) => setName(e.target.value)}
						/>
					</label>
					<label>
						{t('groups.purpose')}
						<textarea
							className={input}
							maxLength={2000}
							value={description}
							onChange={(e) => setDescription(e.target.value)}
						/>
					</label>
					<div>
						{t('groups.model')}
						<DeskModel value={model} onChange={setModel} />
					</div>
					<fieldset className="min-w-0">
						<legend className="font-medium">
							{t('groups.members')} · {ids.length}/32
						</legend>
						<p className="mb-2 text-xs text-muted-foreground">
							{t('groups.eligible')}{' '}
							<Link className="underline" to="/assistants#roster">
								{t('desk.roster')}
							</Link>
						</p>
						{[...new Set([...ids, ...choices.map((a) => a.id)])].map((id) => {
							const checked = ids.includes(id);
							return (
								<div key={id} className="border-b py-2">
									<div className="flex items-center justify-between gap-2">
										<label className="flex min-w-0 items-center gap-2">
											<input
												type="checkbox"
												checked={checked}
												onChange={() =>
													choose(
														checked
															? ids.filter((a) => a !== id)
															: [...ids, id],
													)
												}
											/>
											<BotAvatar agent={id} name={label(id)} />
											<span className="truncate">{label(id)}</span>
										</label>
										{checked && (
											<label className="flex gap-1">
												<input
													type="checkbox"
													checked={paused.includes(id)}
													onChange={() =>
														setPaused(
															paused.includes(id)
																? paused.filter((x) => x !== id)
																: [...paused, id],
														)
													}
												/>
												{t('groups.pause')}
											</label>
										)}
									</div>
									{checked && !choices.some((a) => a.id === id) && (
										<p className="text-destructive">
											{t('groups.member_unavailable')}
										</p>
									)}
									{checked && (
										<details className="mt-1 ml-6 text-xs text-muted-foreground">
											<summary className="cursor-pointer">
												{t(
													models[id]
														? 'collab.member'
														: profiles[id]
															? 'collab.profile'
															: 'collab.workspace',
												)}{' '}
												·
												{(models[id] ?? profiles[id] ?? model)?.model ||
													t('groups.pickModel')}
											</summary>
											<DeskModel
												value={models[id] ?? model}
												onChange={(m) => setModels({ ...models, [id]: m })}
											/>
										</details>
									)}
								</div>
							);
						})}
					</fieldset>
					<label>
						{t('groups.mode')}
						<select
							className={input}
							value={mode}
							onChange={(e) => setMode(e.target.value)}
						>
							{['bot', 'all', 'mentions'].map((v) => (
								<option key={v} value={v}>
									{t('groups.' + v)}
								</option>
							))}
						</select>
					</label>
					<label className="flex items-start gap-2">
						<input
							className="mt-1"
							type="checkbox"
							disabled={!features?.relay}
							checked={relay}
							onChange={(e) => setRelay(e.target.checked)}
						/>
						{t('groups.enableRelay')}
					</label>
					{mode === 'bot' && (
						<label>
							{t('groups.default')}
							<select
								className={input}
								value={primary}
								onChange={(e) => setPrimary(e.target.value)}
							>
								{ids.map((id) => (
									<option key={id} value={id}>
										{label(id)}
									</option>
								))}
							</select>
						</label>
					)}
					{g && (
						<label>
							{t('groups.position')}
							<input
								className={input}
								type="number"
								min={0}
								value={position}
								onChange={(e) => setPosition(Number(e.target.value))}
							/>
						</label>
					)}
					{error && (
						<p role="alert" className="text-destructive">
							{error}
						</p>
					)}
					<div className="flex justify-between gap-3">
						{g && !g.archived && (
							<Button
								variant="outline"
								disabled={busy}
								onClick={() => {
									if (window.confirm(t('groups.archiveConfirm'))) void save(true);
								}}
							>
								{t('groups.archive')}
							</Button>
						)}
						<Button
							className="ml-auto"
							disabled={busy || invalid}
							onClick={() => void save()}
						>
							{t(
								!g
									? 'groups.create'
									: g.archived
										? 'groups.restore'
										: 'groups.save',
							)}
						</Button>
					</div>
				</div>
			</DialogContent>
		</Dialog>
	);
}
