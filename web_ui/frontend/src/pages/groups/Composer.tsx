import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowUp, AtSign, Paperclip, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

import {
	errorLabel,
	groupKey,
	requestId,
	roomPath,
	type Asset,
	type Group,
	type Audience,
} from './data';
import { FileLink } from './FileLink';
import { client } from '@/api/client';
import { BotAvatar } from '@/components/form/BotAvatar';
import { Button } from '@/components/ui/button';
import { useTranslation } from '@/i18n/useI18n';

export function Composer({ group: g, onSent }: { group: Group; onSent: () => void }) {
	const { t } = useTranslation();
	const cache = useQueryClient();
	const prefix = roomPath(g.id);
	const key = JSON.stringify([...groupKey(), 'draft', g.id]);
	const [text, setText] = useState(() => sessionStorage.getItem(key) ?? '');
	const [files, setFiles] = useState<Asset[]>(() =>
		JSON.parse(sessionStorage.getItem(key + '-files') ?? '[]'),
	);
	const [revision, setRevision] = useState(
		() => Number(sessionStorage.getItem(key + '-revision')) || g.revision,
	);
	const empty = !text.trim() && !files.length;
	const changed = !empty && revision !== g.revision;
	useEffect(() => {
		if (empty) setRevision(g.revision);
		sessionStorage.setItem(key + '-revision', String(empty ? g.revision : revision));
	}, [empty, g.revision, key, revision]);
	useEffect(() => {
		sessionStorage.setItem(key + '-files', JSON.stringify(files));
	}, [files, key]);
	const [error, setError] = useState('');
	const [busy, setBusy] = useState(false);
	const input = useRef<HTMLTextAreaElement>(null);
	const picker = useRef<HTMLInputElement>(null);
	const last = useRef<{ key: string; id: string }>(
		JSON.parse(sessionStorage.getItem(key + '-last') ?? '{}'),
	);
	const [cursor, setCursor] = useState(-1);
	const [selected, setSelected] = useState(0);
	const query = cursor < 0 ? undefined : text.slice(0, cursor).match(/(?:^|\s)@([^@\s]*)$/u)?.[1];
	const matches =
		query === undefined
			? []
			: [
					...g.members,
					{ name: 'everyone', id: 'everyone', agent_id: '', paused: false },
				].filter((m) => m.name.toLowerCase().includes(query.toLowerCase()));
	const draft = { text, assets: files.map((f) => f.id), group_revision: g.revision };
	const draftKey = JSON.stringify(draft);
	const [stable, setStable] = useState('');
	useEffect(() => {
		const timer = setTimeout(() => setStable(draftKey), 180);
		return () => clearTimeout(timer);
	}, [draftKey]);
	const preview = useQuery({
		queryKey: ['groupPreview', ...groupKey(), g.id, draftKey],
		enabled: stable === draftKey && !!(text.trim() || files.length),
		retry: false,
		gcTime: 0,
		queryFn: ({ signal }) =>
			client.post<Audience>(prefix + '/preview', draft, undefined, { signal, silent: true }),
	});
	const targets = preview.data?.targets
		.map((mid) => g.members.find((m) => m.id === mid)?.name)
		.join(' · ');
	function edit(value: string, pos: number) {
		setError('');
		setText(value);
		setCursor(pos);
		setSelected(0);
		sessionStorage.setItem(key, value);
	}
	function pick(name: string) {
		const start = cursor - (query?.length ?? 0);
		const value = text.slice(0, start) + name + ' ' + text.slice(cursor);
		const pos = start + name.length + 1;
		edit(value, pos);
		requestAnimationFrame(() => {
			input.current?.focus();
			input.current?.setSelectionRange(pos, pos);
		});
	}
	async function send() {
		if (
			changed ||
			!preview.data ||
			busy ||
			stable !== draftKey ||
			preview.isFetching ||
			preview.error
		)
			return;
		const body = {
			...draft,
			mentions: preview.data.mentions,
			route_digest: preview.data.route_digest,
		};
		const fingerprint = JSON.stringify(body);
		if (last.current.key !== fingerprint) last.current = { key: fingerprint, id: requestId() };
		sessionStorage.setItem(key + '-last', JSON.stringify(last.current));
		setBusy(true);
		try {
			await client.post(
				prefix + '/posts',
				{ ...body, request_id: last.current.id },
				undefined,
				{ silent: true },
			);
			last.current = { key: '', id: '' };
			sessionStorage.removeItem(key + '-last');
			edit('', -1);
			setFiles([]);
			onSent();
		} catch (e) {
			setError(errorLabel(e));
			void preview.refetch();
		} finally {
			setBusy(false);
			void cache.invalidateQueries({ queryKey: groupKey() });
		}
	}
	async function upload(items: File[]) {
		setBusy(true);
		setError('');
		try {
			for (const f of items.slice(0, 6 - files.length)) {
				const form = new FormData();
				form.append('file', f);
				const asset = await client.post<Asset>(prefix + '/assets', form, undefined, {
					silent: true,
				});
				setFiles((prev) => [...prev, asset]);
			}
		} catch (e) {
			setError(errorLabel(e));
		} finally {
			setBusy(false);
		}
	}
	return (
		<div className="mx-auto w-full max-w-4xl px-3 pb-3 sm:px-7 sm:pb-5">
			<div className="relative rounded-2xl border bg-card p-3 shadow-sm">
				{!!matches.length && (
					<div
						role="listbox"
						className="absolute bottom-full left-0 z-10 mb-2 max-h-56 w-64 overflow-auto rounded-xl border bg-popover p-1 shadow-lg"
					>
						{matches.map((m, i) => (
							<button
								type="button"
								key={m.id}
								role="option"
								aria-selected={selected === i}
								className="flex w-full items-center gap-2 rounded-lg p-2 text-sm hover:bg-muted aria-selected:bg-muted"
								onMouseDown={(e) => e.preventDefault()}
								onClick={() => pick(m.name)}
							>
								{m.agent_id ? (
									<BotAvatar agent={m.agent_id} name={m.name} />
								) : (
									<AtSign size={20} />
								)}{' '}
								{m.name} {m.paused && t('groups.pause')}
							</button>
						))}
					</div>
				)}
				<div className="flex flex-wrap gap-1">
					{files.map((f) => (
						<div key={f.id} className="flex items-center min-w-0">
							<FileLink file={f} rid={g.id} />
							<button
								aria-label={t('groups.removeFile')}
								key={f.id}
								className="flex max-w-full items-center gap-1 rounded bg-muted p-1 text-xs"
								disabled={busy}
								onClick={() => setFiles(files.filter((x) => x.id !== f.id))}
							>
								<X size={14} />
							</button>
						</div>
					))}
				</div>
				<textarea
					ref={input}
					rows={2}
					maxLength={32000}
					value={text}
					readOnly={busy}
					aria-label={t('groups.message')}
					placeholder={t('groups.placeholder')}
					className="block max-h-44 min-h-14 w-full resize-y bg-transparent px-1 text-sm leading-6 outline-none"
					onChange={(e) => edit(e.target.value, e.target.selectionStart)}
					onBlur={() => setCursor(-1)}
					onKeyDown={(e) => {
						if (e.nativeEvent.isComposing || e.keyCode === 229) return;
						if (matches.length) {
							if (e.key === 'Escape') {
								setCursor(-1);
								e.preventDefault();
								return;
							}
							if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
								e.preventDefault();
								setSelected(
									(selected + matches.length + (e.key === 'ArrowDown' ? 1 : -1)) %
										matches.length,
								);
								return;
							}
							if (e.key === 'Enter' || e.key === 'Tab') {
								e.preventDefault();
								pick(matches[selected]?.name ?? matches[0].name);
								return;
							}
						}
						if (e.key === 'Enter' && !e.shiftKey) {
							e.preventDefault();
							void send();
						}
					}}
				/>
				{changed && (
					<div role="alert" className="flex flex-wrap items-center gap-1 text-xs">
						{t('groups.changedDraft')}
						<Button
							size="sm"
							variant="outline"
							disabled={!preview.data || preview.isFetching || !!preview.error}
							onClick={() => {
								setRevision(g.revision);
								setError('');
							}}
						>
							{t('groups.confirmTargets')}
						</Button>
					</div>
				)}
				<div className="flex items-center gap-1">
					<Button
						size="icon"
						variant="ghost"
						aria-label={t('groups.mention')}
						disabled={busy}
						onClick={() => {
							const pos = input.current?.selectionStart ?? text.length;
							const insert = pos && !/\s$/.test(text.slice(0, pos)) ? ' @' : '@';
							edit(
								text.slice(0, pos) + insert + text.slice(pos),
								pos + insert.length,
							);
							input.current?.focus();
						}}
					>
						<AtSign />
					</Button>
					<input
						type="file"
						multiple
						hidden
						ref={picker}
						accept="image/png,image/jpeg,image/webp,.txt,.csv,.md,.json"
						onChange={(e) => {
							void upload(Array.from(e.target.files ?? []));
							e.target.value = '';
						}}
					/>
					<Button
						size="icon"
						variant="ghost"
						disabled={busy || files.length >= 6}
						aria-label={t('groups.attach')}
						onClick={() => picker.current?.click()}
					>
						<Paperclip />
					</Button>
					<span
						aria-live="polite"
						className="min-w-0 flex-1 text-xs text-muted-foreground [overflow-wrap:anywhere]"
					>
						{(!changed && error) ||
							(preview.error
								? errorLabel(preview.error)
								: preview.data
									? targets
										? t('groups.audience', {
												names: targets,
												count: preview.data.targets.length,
											})
										: t('groups.recordOnly')
									: t('groups.public'))}
					</span>
					<Button
						className="rounded-full"
						size="icon"
						disabled={
							changed ||
							busy ||
							!preview.data ||
							!!preview.error ||
							stable !== draftKey ||
							preview.isFetching
						}
						aria-label={t('groups.send')}
						onClick={() => void send()}
					>
						<ArrowUp />
					</Button>
				</div>
			</div>
		</div>
	);
}
