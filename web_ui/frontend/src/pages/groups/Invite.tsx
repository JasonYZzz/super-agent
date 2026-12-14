import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';

import {
	errorLabel,
	groupKey,
	groups,
	requestId,
	roomPath,
	useGroupMode,
	useCollaboration,
	useGroups,
	type Audience,
	type Group,
} from './data';
import type { AgentView, ChatModelConfig } from '@/api';
import { client } from '@/api/client';
import { DeskModel } from '@/components/select/DeskModel';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { useWorkbenchDefaults } from '@/hooks/useWorkbenchDefaults';
import { useTranslation } from '@/i18n/useI18n';

export function Invite({
	agent,
	session,
	agents,
}: {
	agent: string;
	session: string;
	agents: AgentView[];
}) {
	const mode = useGroupMode();
	const features = useCollaboration();
	const { t } = useTranslation();
	const cache = useQueryClient();
	const nav = useNavigate();
	const [open, setOpen] = useState(false);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState('');
	const [targets, setTargets] = useState<string[]>([]);
	const [selected, setSelected] = useState<string[]>([]);
	const [text, setText] = useState('');
	const [files, setFiles] = useState<File[]>([]);
	const uploads = useRef(new Map<File, { room: string; id: string }>());
	const defaults = useWorkbenchDefaults();
	const [model, setModel] = useState<ChatModelConfig | null>(defaults.model);
	const attempt = useRef({ key: '', id: '' });
	const choices = agents.filter(
		(a) => a.editable && a.id !== agent && a.data.chat_config.invite_config.invitable,
	);
	const linked = useGroups().data?.filter((g) => g.origin?.session_id === session && !g.parent);
	const origin = { agent_id: agent, session_id: session };
	const history = useQuery({
		queryKey: [...groupKey(), 'share', session],
		enabled: open,
		retry: false,
		queryFn: () => client.get<{ id: string; text: string }[]>('/workbench/shareable', origin),
	});
	if (!features?.collaboration || mode !== 'on' || (!choices.length && !linked?.length))
		return null;
	const names = targets.map((id) => choices.find((a) => a.id === id)?.data.name ?? '');
	const content = [
		text,
		...selected.map((v) =>
			v
				.split('\n')
				.map((l) => '> ' + l)
				.join('\n'),
		),
	].join('\n');
	async function send() {
		setBusy(true);
		setError('');
		try {
			const key = JSON.stringify({
				content,
				targets,
				model,
				files: files.map((f) => [f.name, f.lastModified, f.size]),
			});
			if (attempt.current.key !== key) attempt.current = { key, id: requestId() };
			const request_id = attempt.current.id;
			const g = await client.post<Group>(groups, {
				name: names.join(' · ').slice(0, 100),
				origin,
				mode: 'all',
				members: targets.map((agent_id) => ({ agent_id, model })),
				request_id,
			});
			const assets: string[] = [];
			for (const file of files) {
				const previous = uploads.current.get(file);
				if (previous?.room === g.id) {
					assets.push(previous.id);
					continue;
				}
				const form = new FormData();
				form.append('file', file);
				const result = await client.post<{ id: string }>(roomPath(g.id) + '/assets', form);
				uploads.current.set(file, { room: g.id, id: result.id });
				assets.push(result.id);
			}
			const draft = { text: content, group_revision: g.revision, assets };
			const route = await client.post<Audience>(roomPath(g.id) + '/preview', draft);
			if (route.targets.length !== targets.length) throw Error(t('groups.route_changed'));
			await client.post(roomPath(g.id) + '/posts', {
				...draft,
				mentions: route.mentions,
				route_digest: route.route_digest,
				request_id,
			});
			await cache.invalidateQueries({ queryKey: groupKey() });
			setOpen(false);
			nav('/groups/' + g.id);
		} catch (e) {
			setError(errorLabel(e));
		} finally {
			setBusy(false);
		}
	}
	return (
		<div className="flex items-center justify-end gap-3 overflow-x-auto border-b px-3 py-1 text-xs whitespace-nowrap">
			{linked?.map((g) => (
				<Link className="underline" key={g.id} to={'/groups/' + g.id}>
					{g.name}
					{g.unread ? ' •' : ''}
				</Link>
			))}
			{!!choices.length && (
				<button
					className="p-1 text-muted-foreground hover:text-foreground"
					onClick={() => setOpen(true)}
				>
					{t('groups.invite')}
				</button>
			)}
			<Dialog
				open={open}
				onOpenChange={(v) => {
					if (!busy) setOpen(v);
				}}
			>
				<DialogContent className="max-h-[90dvh] overflow-auto" aria-describedby={undefined}>
					<DialogTitle>{t('groups.invite')}</DialogTitle>
					<p className="text-sm">{t('groups.inviteHelp')}</p>
					<div className="flex flex-wrap gap-3 text-sm">
						{choices.map((a) => (
							<label key={a.id}>
								<input
									type="checkbox"
									checked={targets.includes(a.id)}
									onChange={(e) =>
										setTargets(
											e.target.checked
												? [...targets, a.id]
												: targets.filter((v) => v !== a.id),
										)
									}
								/>{' '}
								@{a.data.name}
							</label>
						))}
					</div>
					<DeskModel value={model} onChange={setModel} />
					<div className="grid max-h-36 min-w-0 gap-1 overflow-y-auto">
						{history.data?.map((m) => (
							<label key={m.id} className="truncate text-sm">
								<input
									type="checkbox"
									checked={selected.includes(m.text)}
									onChange={(e) =>
										setSelected(
											e.target.checked
												? [...selected, m.text]
												: selected.filter((v) => v !== m.text),
										)
									}
								/>{' '}
								{m.text}
							</label>
						))}
					</div>
					<textarea
						className="rounded border p-2"
						placeholder={t('groups.goal')}
						value={text}
						onChange={(e) => setText(e.target.value)}
					/>
					<label className="text-sm">
						{t('groups.attach')}
						<input
							type="file"
							className="block w-full text-sm"
							multiple
							accept="image/png,image/jpeg,image/webp,.txt,.csv,.md,.json"
							onChange={(e) => {
								setFiles(Array.from(e.target.files ?? []));
								attempt.current.key = '';
							}}
						/>
					</label>
					{files.map((f, n) => (
						<p key={n} className="truncate text-sm">
							{f.name} · {Math.ceil(f.size / 1024)} KiB
						</p>
					))}
					<p className="text-sm font-medium">{names.join(' · ')}</p>
					<pre className="max-h-44 overflow-auto rounded bg-muted p-2 text-sm whitespace-pre-wrap">
						{content}
					</pre>
					{error && <p role="alert">{error}</p>}
					<Button
						disabled={
							busy ||
							!model ||
							!targets.length ||
							targets.length > 32 ||
							(!content.trim() && !files.length) ||
							files.length > 6 ||
							files.some((f) => f.size > 6 * 1024 * 1024) ||
							files.reduce((sum, f) => sum + f.size, 0) > 12 * 1024 * 1024 ||
							content.length > 32000
						}
						onClick={() => void send()}
					>
						{t(targets.length > 1 ? 'groups.createAndSend' : 'groups.consult')}
					</Button>
				</DialogContent>
			</Dialog>
		</div>
	);
}
