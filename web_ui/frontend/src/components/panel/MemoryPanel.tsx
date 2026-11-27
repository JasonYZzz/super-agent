import { useQuery } from '@tanstack/react-query';
import { ArrowLeft, Plus, RefreshCw } from 'lucide-react';
import { useState } from 'react';

import { client, getBaseUrl, getUserId } from '@/api/client';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { useTranslation } from '@/i18n/useI18n';

interface Note {
	topic: string;
	kind: 'user' | 'project' | 'reference' | 'feedback';
	description: string;
	body: string;
	revision?: string;
}
type Index = { topics: Pick<Note, 'topic' | 'description'>[]; next_after: string | null };
type Screen = { type: 'list' } | { type: 'new' } | { type: 'read'; topic: string };

export function MemoryPanel({ agentId, idle }: { agentId: string; idle: boolean }) {
	const { t } = useTranslation();
	const [screen, setScreen] = useState<Screen>({ type: 'list' });
	const [cursors, setCursors] = useState<string[]>([]);
	const after = cursors.at(-1);
	const path = '/agents/' + encodeURIComponent(agentId) + '/memory';
	const topicPath = screen.type === 'read' ? path + '/' + encodeURIComponent(screen.topic) : '';
	const scope = ['memory', getBaseUrl(), getUserId(), agentId];
	const index = useQuery({
		queryKey: [...scope, 'index', after],
		enabled: screen.type === 'list',
		staleTime: 0,
		queryFn: ({ signal }) =>
			client.get<Index>(path, after ? { after } : undefined, { silent: true, signal }),
		// Refresh while the panel is visible, including edits made in another session.
		refetchInterval: idle ? 15000 : false,
	});
	const detail = useQuery({
		queryKey: [...scope, 'detail', topicPath],
		enabled: !!topicPath,
		queryFn: ({ signal }) => client.get<Note>(topicPath, undefined, { silent: true, signal }),
		staleTime: 0,
		refetchOnWindowFocus: false,
		refetchOnReconnect: false,
	});
	const back = () => setScreen({ type: 'list' });
	if (screen.type !== 'list')
		return (
			<div className="grid gap-3 p-3">
				<Button className="justify-self-start" size="sm" variant="ghost" onClick={back}>
					<ArrowLeft />
					{t('memory.topics')}
				</Button>
				{screen.type === 'read' && detail.isError ? (
					<p role="alert">{detail.error.message}</p>
				) : screen.type === 'read' && (!detail.data || detail.isFetching) ? (
					<p>{t('common.loading')}</p>
				) : (
					<NoteForm
						key={topicPath || 'create'}
						path={path}
						initial={screen.type === 'read' ? detail.data : undefined}
						onSaved={() => {
							setCursors([]);
							back();
						}}
					/>
				)}
			</div>
		);
	return (
		<section className="grid gap-3 p-3 text-sm">
			<p className="text-muted-foreground">{t('memory.scope')}</p>
			<div className="flex gap-2">
				<Button size="sm" onClick={() => setScreen({ type: 'new' })}>
					<Plus />
					{t('memory.new')}
				</Button>
				<Button
					size="icon-sm"
					variant="outline"
					aria-label={t('memory.refresh')}
					onClick={() => void index.refetch()}
				>
					<RefreshCw />
				</Button>
			</div>
			{index.isError ? (
				<p role="alert">{index.error.message}</p>
			) : index.isPending ? (
				<p>{t('common.loading')}</p>
			) : !index.data.topics.length ? (
				<p className="text-muted-foreground">{t('memory.empty')}</p>
			) : (
				<ul className="divide-y">
					{index.data.topics.map((note) => (
						<li key={note.topic}>
							<button
								className="w-full rounded-md p-2 text-left hover:bg-accent"
								onClick={() => setScreen({ type: 'read', topic: note.topic })}
							>
								<div className="break-words font-medium">{note.description}</div>
								<div className="font-mono text-xs text-muted-foreground">
									{note.topic}
								</div>
							</button>
						</li>
					))}
				</ul>
			)}
			<div className="flex gap-2">
				{after && (
					<Button
						size="sm"
						variant="outline"
						onClick={() => setCursors(cursors.slice(0, -1))}
					>
						{t('memory.previous')}
					</Button>
				)}
				{index.data?.next_after && (
					<Button
						size="sm"
						variant="outline"
						onClick={() => setCursors([...cursors, index.data!.next_after!])}
					>
						{t('memory.next')}
					</Button>
				)}
			</div>
		</section>
	);
}

function NoteForm({
	path,
	initial,
	onSaved,
}: {
	path: string;
	initial?: Note;
	onSaved: () => void;
}) {
	const { t } = useTranslation();
	const [note, setNote] = useState<Note>(
		() => initial ?? { topic: '', kind: 'user', description: '', body: '' },
	);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState('');
	const [confirm, setConfirm] = useState(false);
	const commit = async (remove: boolean) => {
		setBusy(true);
		setError('');
		const url = path + '/' + encodeURIComponent(note.topic);
		try {
			if (remove && note.revision)
				await client.stream(url, {
					method: 'DELETE',
					params: { expected_revision: note.revision },
					silent: true,
				});
			else
				await client.stream(url, {
					method: 'PUT',
					body: {
						kind: note.kind,
						description: note.description,
						body: note.body,
						expected_revision: note.revision,
					},
					silent: true,
				});
			onSaved();
		} catch (e) {
			setError((e as Error).message);
		} finally {
			setBusy(false);
		}
	};
	return (
		<form
			className="grid gap-3 text-sm"
			onSubmit={(event) => {
				event.preventDefault();
				void commit(false);
			}}
		>
			<label>
				{t('memory.topic')}
				<Input
					disabled={!!initial || busy}
					required
					pattern="[a-z0-9][a-z0-9_\-]{0,63}"
					maxLength={64}
					placeholder="report-format"
					value={note.topic}
					onChange={(e) => setNote({ ...note, topic: e.target.value })}
				/>
			</label>
			<label>
				{t('memory.kind')}
				<select
					className="block w-full rounded-md border bg-background p-2"
					value={note.kind}
					onChange={(e) => setNote({ ...note, kind: e.target.value as Note['kind'] })}
				>
					{(['user', 'project', 'feedback', 'reference'] as const).map((kind) => (
						<option key={kind} value={kind}>
							{t('memory.' + kind)}
						</option>
					))}
				</select>
			</label>
			<label>
				{t('memory.description')}
				<Input
					required
					maxLength={160}
					value={note.description}
					onChange={(e) => setNote({ ...note, description: e.target.value })}
				/>
			</label>
			<label>
				{t('memory.body')}
				<Textarea
					className="min-h-28"
					required
					maxLength={8000}
					value={note.body}
					onChange={(e) => setNote({ ...note, body: e.target.value })}
				/>
			</label>
			{error && (
				<p role="alert" className="text-destructive">
					{error}
				</p>
			)}
			{confirm ? (
				<div className="grid gap-2">
					<p>{t('memory.confirm', { topic: note.topic })}</p>
					<div className="flex gap-2">
						<Button
							type="button"
							variant="destructive"
							disabled={busy}
							onClick={() => void commit(true)}
						>
							{t('common.delete')}
						</Button>
						<Button
							type="button"
							variant="outline"
							disabled={busy}
							onClick={() => setConfirm(false)}
						>
							{t('common.cancel')}
						</Button>
					</div>
				</div>
			) : (
				<div className="flex gap-2">
					<Button type="submit" disabled={busy}>
						{t('common.save')}
					</Button>
					{initial && (
						<Button
							type="button"
							variant="outline"
							disabled={busy}
							onClick={() => setConfirm(true)}
						>
							{t('common.delete')}
						</Button>
					)}
				</div>
			)}
		</form>
	);
}
