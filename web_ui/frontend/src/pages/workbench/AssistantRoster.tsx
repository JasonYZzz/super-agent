import { useQuery } from '@tanstack/react-query';
import { ChevronRight, Plus, Settings2, UsersRound } from 'lucide-react';
import { useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';

import type { AgentView, ChatModelConfig, TeamRecord } from '@/api';
import { client } from '@/api/client';
import { assistantScope } from '@/api/runs';
import { AgentDialog } from '@/components/dialog/AgentDialog';
import { EditAgentDialog } from '@/components/dialog/EditAgentDialog';
import { BotAvatar } from '@/components/form/BotAvatar';
import { ProjectDesk } from '@/components/projects/ProjectDesk';
import { DeskModel } from '@/components/select/DeskModel';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { useAgents } from '@/hooks/useAgents';
import { useHarnessCapabilities } from '@/hooks/useHarnessCapabilities';
import { useWorkbenchDefaults } from '@/hooks/useWorkbenchDefaults';
import { useTranslation } from '@/i18n/useI18n';
import { ImportRole } from '@/pages/groups/BotHome';
import { useRoleDefaults, useGroupMode, useCollaboration } from '@/pages/groups/data';

interface NativeTeam extends TeamRecord {
	leader_agent_id: string;
}

function AssembleTeam({ agents, created }: { agents: AgentView[]; created: () => void }) {
	const { t } = useTranslation();
	const navigate = useNavigate();
	const defaults = useWorkbenchDefaults();
	const [open, setOpen] = useState(false);
	const [name, setName] = useState('');
	const [description, setDescription] = useState('');
	const [leader, setLeader] = useState('');
	const [members, setMembers] = useState<string[]>([]);
	const [model, setModel] = useState<ChatModelConfig | null>(null);
	const profiles = useRoleDefaults();
	const overridesEnabled = useCollaboration()?.multi_bot?.write === true;
	const [overrides, setOverrides] = useState<Record<string, ChatModelConfig | null>>({});
	const chosen = members.filter((id) => overrides[id]);
	const overrideBlocked = chosen.length > 0 && !overridesEnabled;
	function disambiguate(agent: AgentView) {
		const name = agent.data.name;
		return mine.filter((a) => a.data.name === name).length > 1
			? name + ' · ' + agent.id.slice(-8)
			: name;
	}
	const [error, setError] = useState('');
	const [busy, setBusy] = useState(false);
	const key = useRef('');
	const mine = agents.filter((a) => a.editable);
	const choices = mine.filter(
		(a) => a.id !== leader && a.data.chat_config.invite_config.invitable,
	);
	function change(next: boolean) {
		if (busy) return;
		if (next) {
			setName('');
			setDescription('');
			setLeader(mine[0]?.id ?? '');
			setMembers([]);
			setOverrides({});
			setModel(defaults.model);
			setError('');
			key.current = crypto.randomUUID();
		}
		setOpen(next);
	}
	async function submit() {
		if (busy || overrideBlocked || !name.trim() || !leader || !members.length || !model) return;
		setBusy(true);
		setError('');
		try {
			const team = await client.post<NativeTeam>(
				'/workbench/teams',
				{
					name: name.trim(),
					description: description.trim(),
					leader,
					members,
					model,
					...(chosen.length
						? {
								member_models: Object.fromEntries(
									chosen.map((id) => [id, overrides[id]]),
								),
							}
						: {}),
					request_id: key.current,
				},
				undefined,
				{ silent: true },
			);
			created();
			setOpen(false);
			navigate('/chat/' + team.leader_agent_id + '/' + team.session_id);
		} catch (e) {
			setError(String(e));
		} finally {
			setBusy(false);
		}
	}
	return (
		<Dialog open={open} onOpenChange={change}>
			<DialogTrigger asChild>
				<Button variant="outline">
					<UsersRound />
					{t('people.assemble')}
				</Button>
			</DialogTrigger>
			<DialogContent aria-describedby={undefined} className="max-h-[90dvh] overflow-y-auto">
				<DialogTitle>{t('people.assemble')}</DialogTitle>
				<form
					className="grid gap-4 text-sm"
					onSubmit={(e) => {
						e.preventDefault();
						void submit();
					}}
				>
					<label className="grid gap-1">
						{t('people.teamName')}
						<input
							className="min-h-10 rounded-lg border px-3"
							required
							maxLength={100}
							value={name}
							onChange={(e) => setName(e.target.value)}
						/>
					</label>
					<label className="grid gap-1">
						{t('people.charter')}
						<textarea
							className="rounded-lg border p-2"
							maxLength={2000}
							value={description}
							onChange={(e) => setDescription(e.target.value)}
						/>
					</label>
					<label className="grid gap-1">
						{t('people.leader')}
						<select
							className="min-h-10 rounded-lg border px-2"
							value={leader}
							onChange={(e) => {
								setLeader(e.target.value);
								setOverrides({ ...overrides, [e.target.value]: null });
								setMembers(members.filter((id) => id !== e.target.value));
							}}
						>
							{mine.map((a) => (
								<option key={a.id} value={a.id}>
									{disambiguate(a)}
								</option>
							))}
						</select>
					</label>
					<fieldset>
						<legend>{t('people.members')}</legend>
						{choices.map((a) => (
							<label key={a.id} className="flex min-h-10 items-center gap-2">
								<input
									type="checkbox"
									checked={members.includes(a.id)}
									onChange={(e) => {
										if (!e.target.checked)
											setOverrides({ ...overrides, [a.id]: null });
										setMembers(
											e.target.checked
												? [...members, a.id]
												: members.filter((id) => id !== a.id),
										);
									}}
								/>
								{disambiguate(a)}
							</label>
						))}
						{!choices.length && (
							<p className="mt-1 text-muted-foreground">{t('people.inviteHint')}</p>
						)}
					</fieldset>
					<div className="grid gap-1">
						{t('people.teamModel')}
						<DeskModel value={model} onChange={setModel} />
					</div>
					{(overridesEnabled || overrideBlocked) && model && members.length > 0 && (
						<fieldset className="grid gap-3 rounded-lg border p-3">
							<legend>{t('people.memberModels')}</legend>
							{choices
								.filter((a) => members.includes(a.id))
								.map((a) => (
									<div key={a.id} className="grid min-w-0 gap-1">
										<label className="flex items-center gap-2">
											<input
												type="checkbox"
												checked={!!overrides[a.id]}
												onChange={(e) =>
													setOverrides({
														...overrides,
														[a.id]: e.target.checked ? model : null,
													})
												}
											/>
											{t('people.pinMember', { name: disambiguate(a) })}
										</label>
										{overrides[a.id] ? (
											<DeskModel
												value={overrides[a.id]}
												onChange={(next) =>
													setOverrides({ ...overrides, [a.id]: next })
												}
											/>
										) : (
											<small className="break-all text-muted-foreground">
												{profiles[a.id]
													? t('collab.profile') +
														' · ' +
														profiles[a.id].model
													: t('people.fromTeam', { model: model.model })}
											</small>
										)}
									</div>
								))}
						</fieldset>
					)}
					{overrideBlocked && <p role="alert">{t('people.overrideBlocked')}</p>}
					{error && <p role="alert">{error}</p>}
					<Button
						type="submit"
						disabled={
							busy ||
							overrideBlocked ||
							!model ||
							!name.trim() ||
							!members.length ||
							members.length > 20
						}
					>
						{t(busy ? 'common.creating' : 'people.createTeam')}
					</Button>
				</form>
			</DialogContent>
		</Dialog>
	);
}

export function AssistantRoster() {
	const { t } = useTranslation();
	const { agents, loading, error, refetch } = useAgents();
	const [edit, setEdit] = useState<AgentView | null>(null);
	const caps = useHarnessCapabilities();
	const groupMode = useGroupMode();
	const p1 = useCollaboration()?.collaboration;
	const teams = useQuery({
		queryKey: ['assistant-teams', ...assistantScope()],
		queryFn: () => client.get<NativeTeam[]>('/workbench/teams'),
		enabled: !!caps.data?.assistant_workspace,
	});
	return (
		<div className="space-y-5">
			<div className="flex flex-wrap gap-2">
				<AgentDialog onCreated={refetch}>
					<Button>
						<Plus />
						{t('people.newAgent')}
					</Button>
				</AgentDialog>
				<ProjectDesk />
				{!!p1 && groupMode === 'on' && <ImportRole refresh={() => void refetch()} />}
				{groupMode !== 'off' && (
					<Button asChild variant="outline">
						<Link to="/groups">{t('groups.title')}</Link>
					</Button>
				)}
				{caps.data?.assistant_workspace && (
					<AssembleTeam agents={agents} created={() => void teams.refetch()} />
				)}
			</div>
			{loading && <p role="status">{t('desk.loading')}</p>}
			{error && (
				<p role="alert">
					{String(error)}{' '}
					<button onClick={() => void refetch()}>{t('desk.reload')}</button>
				</p>
			)}
			<div className="divide-y rounded-xl border bg-card px-3">
				{!loading && !error && !agents.length && (
					<p className="p-3 text-sm">{t('people.emptyRoster')}</p>
				)}
				{agents.map((a) => (
					<div key={a.id} className="flex items-center gap-2 py-1">
						<Link
							className="flex min-w-0 flex-1 items-center gap-3 rounded-lg px-2 py-3 hover:bg-muted"
							to={'/chat/' + a.id}
						>
							<BotAvatar agent={a.id} name={a.data.name} />
							<span className="grid min-w-0 flex-1">
								<strong className="truncate text-sm">{a.data.name}</strong>
								<small className="truncate text-muted-foreground">
									{a.data.chat_config.invite_config.invite_description ||
										a.data.system_prompt}
								</small>
							</span>
							<ChevronRight size={16} />
						</Link>
						{!!p1 && a.editable && groupMode !== 'off' && (
							<Button size="sm" variant="outline" asChild>
								<Link to={'/bots/' + a.id}>{t('groups.botPage')}</Link>
							</Button>
						)}
						{a.editable && (
							<Button
								variant="ghost"
								size="icon"
								aria-label={t('people.editAgent', { name: a.data.name })}
								onClick={() => setEdit(a)}
							>
								<Settings2 />
							</Button>
						)}
					</div>
				))}
			</div>
			{edit && (
				<EditAgentDialog
					open
					agent={edit}
					onOpenChange={(open) => {
						if (!open) setEdit(null);
					}}
					onUpdated={refetch}
				/>
			)}
			{caps.data?.assistant_workspace && (
				<section>
					<h2 className="mb-2 text-lg font-medium">{t('people.teams')}</h2>
					{teams.isPending && <p>{t('desk.loading')}</p>}
					{teams.isError && (
						<p role="alert">
							{String(teams.error)}{' '}
							<button onClick={() => void teams.refetch()}>{t('desk.reload')}</button>
						</p>
					)}
					{teams.data?.length === 0 && (
						<p className="text-sm text-muted-foreground">{t('people.emptyTeams')}</p>
					)}
					{teams.data?.map((team) => (
						<Link
							className="flex min-h-12 items-center gap-3 border-b py-3 hover:bg-muted"
							key={team.id}
							to={'/chat/' + team.leader_agent_id + '/' + team.session_id}
						>
							<UsersRound size={18} />
							<span className="grid min-w-0 flex-1">
								<strong className="truncate text-sm">{team.data.name}</strong>
								<small className="truncate text-muted-foreground">
									{team.data.description}
								</small>
							</span>
							<ChevronRight size={16} />
						</Link>
					))}
				</section>
			)}
		</div>
	);
}
