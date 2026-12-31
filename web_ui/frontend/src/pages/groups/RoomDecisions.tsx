import { useQuery } from '@tanstack/react-query';
import { useRef, useState } from 'react';

import { errorLabel, groupKey, requestId, roomPath, type Group, type Post } from './data';
import { client } from '@/api/client';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { useTranslation } from '@/i18n/useI18n';

type Decision = {
	id: string;
	seq: number;
	topic: string;
	text: string;
	version: number;
	visibility: 'internal' | 'guests';
	expires: number;
	state: 'proposed' | 'approved' | 'revoked' | 'replaced' | 'dismissed';
};

export function RoomDecisions({ group, post }: { group: Group; post: Post }) {
	const { t } = useTranslation();
	const [open, setOpen] = useState(false);
	const [topic, setTopic] = useState('');
	const [text, setText] = useState('');
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState('');
	const attempt = useRef({ key: '', id: '' });
	const path = roomPath(group.id) + '/decisions';
	const query = useQuery({
		queryKey: [...groupKey(), 'decisions', group.id],
		enabled: open,
		gcTime: 0,
		refetchInterval: open ? 15000 : false,
		queryFn: () => client.get<{ history: Decision[] }>(path),
	});
	const history = query.data?.history ?? [];
	const previous = history.find((d) => d.state === 'approved' && d.topic === topic.trim());
	async function apply(body: Record<string, unknown>, id?: string) {
		if (busy) return;
		setBusy(true);
		setError('');
		const key = JSON.stringify([group.id, id, body]);
		if (attempt.current.key !== key) attempt.current = { key, id: requestId() };
		try {
			await client.post(
				id ? path + '/' + id : path,
				{ ...body, request_id: attempt.current.id },
				undefined,
				{ silent: true },
			);
			attempt.current.key = '';
			if (!id) {
				setTopic('');
				setText('');
			}
		} catch (e) {
			setError(errorLabel(e));
		} finally {
			await query.refetch();
			setBusy(false);
		}
	}
	return (
		<Dialog open={open} onOpenChange={setOpen}>
			<DialogTrigger asChild>
				<button type="button" className="hover:text-foreground">
					{t('decisions.title')}
				</button>
			</DialogTrigger>
			<DialogContent className="max-h-[90dvh] overflow-y-auto" aria-describedby={undefined}>
				<DialogTitle>{t('decisions.title')}</DialogTitle>
				<p className="text-sm text-muted-foreground">
					{t('decisions.scope', { seq: post.seq })}
				</p>
				<form
					className="grid gap-3 text-sm"
					onSubmit={(e) => {
						e.preventDefault();
						const days = Number(new FormData(e.currentTarget).get('days'));
						void apply({
							post: post.id,
							revision: group.revision,
							topic: topic.trim(),
							text: text.trim(),
							days,
							previous: previous?.id,
							visibility: 'internal',
						});
					}}
				>
					<label className="grid gap-1">
						{t('decisions.topic')}
						<input
							required
							className="rounded border p-2"
							maxLength={80}
							value={topic}
							onChange={(e) => setTopic(e.target.value)}
						/>
					</label>
					<label className="grid gap-1">
						{t('decisions.content')}
						<textarea
							required
							className="rounded border p-2"
							rows={3}
							maxLength={1200}
							value={text}
							onChange={(e) => setText(e.target.value)}
						/>
					</label>
					<label className="flex items-center justify-between">
						{t('decisions.days')}
						<input
							required
							className="w-24 rounded border p-2"
							type="number"
							name="days"
							min={1}
							max={365}
							defaultValue={30}
						/>
					</label>
					{previous && (
						<p className="break-words text-muted-foreground">
							{t('decisions.replaces')} {previous.text}
						</p>
					)}
					<Button
						type="submit"
						disabled={busy || !topic.trim() || !text.trim() || !query.isSuccess}
					>
						{t('decisions.propose')}
					</Button>
				</form>
				{(error || query.error) && (
					<p role="alert" className="text-destructive">
						{error || errorLabel(query.error)}
					</p>
				)}
				<ul className="divide-y text-sm">
					{history.map((d) => {
						const expired = query.dataUpdatedAt >= d.expires * 1000;
						const actions =
							d.state === 'approved'
								? ['revoke']
								: d.state === 'proposed'
									? expired || d.visibility === 'guests'
										? ['dismiss']
										: ['approve', 'dismiss']
									: [];
						return (
							<li key={d.id} className="grid gap-2 break-words py-3">
								<strong>
									{d.topic} · {t('decisions.' + d.state)}
								</strong>
								<p className="whitespace-pre-wrap">{d.text}</p>
								<small className="text-muted-foreground">
									#{d.seq} · v{d.version} · {t('decisions.' + d.visibility)} ·{' '}
									{t(expired ? 'decisions.expired' : 'decisions.expires')}{' '}
									{new Date(d.expires * 1000).toLocaleDateString()}
								</small>
								<div className="flex flex-wrap gap-2">
									{actions.map((action) => (
										<Button
											type="button"
											key={action}
											size="sm"
											variant="outline"
											disabled={busy}
											onClick={() =>
												void apply({ version: d.version, action }, d.id)
											}
										>
											{t('decisions.' + action)}
										</Button>
									))}
									{d.state !== 'proposed' && (
										<Button
											type="button"
											size="sm"
											variant="ghost"
											disabled={busy}
											onClick={() => {
												setTopic(d.topic);
												setText(d.text);
											}}
										>
											{t('decisions.reuse')}
										</Button>
									)}
								</div>
							</li>
						);
					})}
				</ul>
			</DialogContent>
		</Dialog>
	);
}
