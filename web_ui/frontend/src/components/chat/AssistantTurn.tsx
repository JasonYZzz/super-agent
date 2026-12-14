import type { ContentBlock } from '@agentscope-ai/agentscope/message';
import { BookText, KeyRound, Paperclip, ShieldCheck } from 'lucide-react';
import { useEffect, useState, type ReactNode, type RefObject } from 'react';
import { Link, useLocation } from 'react-router-dom';

import { UserPrompt, type EditMessage } from './MessageActions';
import { credentialValue, runApi, terminal, type Run } from '@/api/runs';
import { ActivityBlocks } from '@/components/chat/ASMessageBubble';
import { RunActivity } from '@/components/chat/RunActivity';
import { RunDelivery } from '@/components/chat/RunDelivery';
import { DocumentPreview } from '@/components/dialog/DocumentPreview';
import { BotAvatar } from '@/components/form/BotAvatar';
import { Markdown } from '@/components/markdown';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { useHarnessCapabilities } from '@/hooks/useHarnessCapabilities';
import { useTranslation } from '@/i18n/useI18n';
import { canPreview } from '@/lib/document-preview';
import { CreateScheduleDialog } from '@/pages/schedule/create-schedule-dialog';

const skillKeys: Record<string, string> = {
	'project-brief': 'run.skills.projectBrief',
	'decision-review': 'run.skills.decisionReview',
	'research-landscape-report': 'run.skills.landscapeReport',
	'research-landscape-ppt': 'run.skills.landscapePpt',
};
const skillReference = /^Skill to use: "([\w-]+)"$/;
const authorizationPrompt =
	/^(?:预检通过，请确认本次远程处理|已获授权，(?:等待服务端配置|请在本条回复中填写))/;
const authorizationReply = '同意本次远程处理及可能产生的费用。';

export function AssistantTurn({
	run,
	credentialRef,
	onEdit,
	refresh,
	answered = false,
	activityBlocks = [],
	children,
}: {
	run: Run;
	onEdit?: EditMessage;
	credentialRef: RefObject<HTMLInputElement | null>;
	refresh: () => void | Promise<unknown>;
	/** The delivered answer is already on screen as the reply's own closing text. */
	answered?: boolean;
	activityBlocks?: ContentBlock[];
	children?: ReactNode;
}) {
	const [error, setError] = useState('');
	const [busy, setBusy] = useState(false);
	const { data: capabilities } = useHarnessCapabilities();
	const [draft, setDraft] = useState<
		(NonNullable<Run['schedule_draft']> & { agentId: string }) | null
	>(null);
	const { t } = useTranslation();
	const { id, reason, result, state } = run;
	const { hash } = useLocation();
	useEffect(() => {
		if (hash === '#' + id) document.getElementById(id)?.scrollIntoView({ block: 'center' });
	}, [hash, id]);

	async function act(action: string, consent = false) {
		setBusy(true);
		setError('');
		try {
			await runApi.control(run, action, crypto.randomUUID(), '', consent);
		} catch (e) {
			setError(e instanceof Error ? e.message : t('run.actionError'));
		} finally {
			try {
				await refresh();
			} finally {
				setBusy(false);
			}
		}
	}

	const goalLines = run.goal.split(/\r?\n/);
	const explicitSkills = goalLines.flatMap((line) => {
		const match = skillReference.exec(line);
		return match ? [match[1]] : [];
	});
	const title =
		[...Object.keys(run.skill_versions ?? {}), ...explicitSkills]
			.map((name) => (skillKeys[name] ? t(skillKeys[name]) : ''))
			.find(Boolean) ?? '';
	const shownSkills = [...new Set([...explicitSkills, ...Object.keys(run.skill_versions ?? {})])];
	const goal = explicitSkills.length
		? goalLines
				.filter((line) => !skillReference.test(line))
				.join('\n')
				.trim()
		: run.goal;
	const credential = run.credential_input;
	const awaitingConsent =
		state === 'waiting_user' && reason === 'consent' && run.detail !== '已记录本次远程授权';
	const awaitingCredential = state === 'waiting_user' && reason === 'credential';
	const authorized =
		!!title &&
		run.dialogue.some((line) => line.role === 'user' && line.text === authorizationReply);
	const conversationLines = run.dialogue.filter(
		(line) =>
			line.role !== 'assistant' ||
			!['请在会话中处理当前工具请求', '已达到任务预算，可追加预算以继续本次任务'].includes(
				line.text,
			),
	);
	const dialogue = conversationLines.map((line, index) => {
		if (
			line.role === 'assistant' &&
			(result ||
				(title && authorizationPrompt.test(line.text)) ||
				(!result && index === conversationLines.length - 1 && line.text === run.detail))
		)
			return null;
		if (authorized && line.role === 'user' && line.text === authorizationReply) return null;
		if (line.role === 'assistant') {
			return (
				<div key={index} className="min-w-0 wrap-anywhere">
					<Markdown mode="static">{line.text}</Markdown>
				</div>
			);
		}
		return <UserPrompt key={index} text={line.text} />;
	});
	const activityDialogue = result
		? conversationLines.map((line, index) => {
				if (line.role !== 'assistant' || (title && authorizationPrompt.test(line.text)))
					return null;
				return (
					<div key={index} className="min-w-0 wrap-anywhere">
						<Markdown mode="static">{line.text}</Markdown>
					</div>
				);
			})
		: null;

	const hasActivity = activityDialogue?.some(Boolean) || activityBlocks.length > 0;

	const actions = (
		<>
			{awaitingConsent && (
				<div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
					<p className="min-w-0 text-sm leading-relaxed text-muted-foreground">
						{t('run.consentPrompt')}
					</p>
					<Button size="lg" disabled={busy} onClick={() => void act('input', true)}>
						{t('run.consentAccept')}
					</Button>
				</div>
			)}
			{awaitingCredential && (
				<p className="flex items-start gap-2 text-sm leading-relaxed text-muted-foreground">
					<ShieldCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
					{credential ? t('run.credentialAuthorized') : run.detail}
				</p>
			)}
			{credential && (
				<form
					className={`grid gap-2 ${awaitingConsent ? 'border-t pt-3' : ''}`}
					onSubmit={async (event) => {
						event.preventDefault();
						const field = credentialRef.current;
						if (busy || !field || !field.value.trim()) return;
						const value =
							credentialValue(field.value, credential.name) ?? field.value.trim();
						field.value = '';
						setBusy(true);
						setError('');
						try {
							await runApi.setCredential(run, value);
						} catch {
							setError(t('run.credentialError'));
						} finally {
							try {
								await refresh();
							} finally {
								setBusy(false);
							}
						}
					}}
				>
					<label
						htmlFor={`${id}-credential`}
						className="flex items-center gap-2 font-medium"
					>
						<KeyRound aria-hidden="true" className="size-4 text-muted-foreground" />
						{credential.label}
					</label>
					<div className="flex max-w-lg flex-wrap items-center gap-2">
						<Input
							ref={credentialRef}
							id={`${id}-credential`}
							data-credential={credential.name}
							type="password"
							autoComplete="off"
							spellCheck={false}
							disabled={busy}
							required
							maxLength={1100}
							aria-describedby={`${id}-credential-help`}
							className="h-9 min-w-0 flex-1 basis-44 bg-background"
						/>
						<Button
							type="submit"
							variant={awaitingConsent ? 'outline' : 'default'}
							size="lg"
							disabled={busy}
						>
							{t('run.credentialSubmit')}
						</Button>
					</div>
					<p
						id={`${id}-credential-help`}
						className="text-xs leading-relaxed text-muted-foreground"
					>
						{t('run.credentialHelp')}
					</p>
				</form>
			)}
			{state !== 'canceling' && (
				<div className="flex flex-wrap items-center gap-2">
					{state === 'waiting_reconciliation' && (
						<Button size="lg" disabled={busy} onClick={() => void act('recheck')}>
							{t('run.recheck')}
						</Button>
					)}
					{state === 'waiting_user' && ['input', 'stalled'].includes(reason ?? '') && (
						<Button
							size="lg"
							variant="outline"
							disabled={busy}
							onClick={() => void act('resume')}
						>
							{t('run.resume')}
						</Button>
					)}
					{state === 'waiting_user' && reason === 'budget' && (
						<Button size="lg" disabled={busy} onClick={() => void act('extend')}>
							{t('run.extend')}
						</Button>
					)}
					{!terminal(state) && (
						<Button
							size="lg"
							variant="ghost"
							className="text-muted-foreground"
							disabled={busy}
							onClick={() => void act('cancel')}
						>
							{t('run.cancel')}
						</Button>
					)}
					{['failed', 'canceled'].includes(state) && (
						<Button
							size="lg"
							variant="outline"
							disabled={busy}
							onClick={() => void act('retry')}
						>
							{t('run.retry')}
						</Button>
					)}
				</div>
			)}
			{authorized && !awaitingCredential && run.detail !== '已记录本次远程授权' && (
				<p className="flex items-center gap-2 text-xs text-muted-foreground">
					<ShieldCheck aria-hidden="true" className="size-4 shrink-0" />{' '}
					{t('run.authorized')}
				</p>
			)}
		</>
	);

	return (
		<section className="flex min-w-0 flex-col gap-3 py-2" data-assistant-turn={id} id={id}>
			{run.edit_source && (
				<Link
					className="self-center text-xs text-muted-foreground hover:underline"
					to={`/chat/${run.agent_id}/${run.edit_source.session_id}${run.edit_source.run_id ? '#' + run.edit_source.run_id : ''}`}
				>
					{t('messageBubble.viewOriginal')}
				</Link>
			)}
			<UserPrompt
				text={goal}
				messageId={run.message_ids[0]}
				runId={id}
				onEdit={run.editable ? onEdit : undefined}
			>
				{(shownSkills.length > 0 || run.attachments.length > 0) && (
					<ul
						className={`grid gap-1.5 text-xs text-muted-foreground ${goal ? 'border-t pt-2' : ''}`}
					>
						{shownSkills.map((name) => (
							<li key={name}>
								<DocumentPreview
									name="SKILL.md"
									title={name}
									load={(signal) =>
										run.skill_versions?.[name]
											? runApi.skillDocument(run.id, name, signal)
											: Promise.resolve(new Blob([t('skill.noReadme')]))
									}
								>
									<button
										type="button"
										className="flex items-center gap-2 text-left hover:underline"
									>
										<BookText className="size-3.5 shrink-0" />
										{skillKeys[name] ? t(skillKeys[name]) : name}
									</button>
								</DocumentPreview>
							</li>
						))}
						{run.attachments.map((name, index) => (
							<li key={index} className="flex min-w-0 items-center gap-2">
								<Paperclip className="size-3.5 shrink-0" />
								{canPreview(name) ? (
									<DocumentPreview
										name={name}
										load={(signal) => runApi.attachment(run.id, index, signal)}
									>
										<button
											type="button"
											className="text-left wrap-anywhere hover:underline"
										>
											{name}
										</button>
									</DocumentPreview>
								) : (
									name
								)}
							</li>
						))}
					</ul>
				)}
			</UserPrompt>
			{dialogue}
			{run.team && (
				<section
					className="grid min-w-0 gap-3 rounded-xl border bg-card p-4 sm:p-5"
					aria-label={t('teamReview.chip')}
				>
					<h3 className="flex items-center gap-2 text-sm font-semibold">
						<BotAvatar agent={run.agent_id} name={t('teamReview.chip')} />
						{t('teamReview.heading', {
							revision: run.team.revision,
							count: run.team.count,
						})}
					</h3>
					<div className="flex flex-wrap gap-3 text-sm underline">
						<Link to="/assistants">{t('desk.assistants')}</Link>
						{run.source_event && (
							<Link
								to={
									'/sources?thread=' +
									encodeURIComponent(run.source_event.thread) +
									'&event=' +
									run.source_event.id
								}
							>
								{t('desk.sourceTrace', {
									thread: run.source_event.thread,
									event: run.source_event.external_id,
									version: run.source_event.policy_version,
								})}
							</Link>
						)}
					</div>
					<DocumentPreview
						key={run.team.source}
						name={run.team.filename}
						load={(signal) => runApi.attachment(run.id, 0, signal, run.team!.revision)}
					>
						<button className="max-w-full break-all justify-self-start text-left text-sm underline">
							{t('teamReview.input', { filename: run.team.filename })}
						</button>
					</DocumentPreview>
					<ul className="divide-y border-y">
						{run.team.members.map((member) => (
							<li
								key={member.role}
								className="flex flex-wrap items-center gap-2 py-2.5 text-sm"
							>
								<BotAvatar
									agent={member.agent_id}
									name={member.name}
									fallback={member.avatar_id}
								/>
								<span>
									{t('teamReview.' + member.role, { defaultValue: member.name })}
								</span>
								<span className="ml-auto text-muted-foreground">
									{t('teamReview.states.' + member.state, {
										defaultValue: member.state,
									})}
								</span>
								<details className="basis-full text-xs text-muted-foreground">
									<summary className="w-fit cursor-pointer">
										{t('teamReview.details')}
									</summary>
									<div className="mt-1 flex flex-wrap gap-x-3">
										<span>
											{t('teamReview.attempt', { count: member.attempt })}
										</span>
										{member.tokens !== undefined && (
											<span>
												{t('teamReview.tokens', { count: member.tokens })}
											</span>
										)}
										{member.estimated !== undefined && (
											<span>
												{t('teamReview.estimated', {
													count: member.estimated,
												})}
											</span>
										)}
									</div>
								</details>
								{member.state === 'unknown' && (
									<span className="text-xs">
										{t('teamReview.held', { count: member.reservation ?? 0 })}
									</span>
								)}
								{member.state === 'failed' && (
									<>
										<span>{member.detail}</span>
										{!terminal(state) && (
											<Button
												size="sm"
												variant="outline"
												disabled={busy}
												onClick={() =>
													void act(
														'assignments/' + member.role + '/retry',
													)
												}
											>
												{t('teamReview.retry')}
											</Button>
										)}
									</>
								)}
							</li>
						))}
					</ul>
					{run.draft_available && reason === 'team_approval' && (
						<div className="flex flex-wrap gap-2">
							<DocumentPreview
								name="review.md"
								load={(signal) => runApi.draft(run.id, signal)}
							>
								<Button variant="outline">{t('teamReview.preview')}</Button>
							</DocumentPreview>
							<Button disabled={busy} onClick={() => void act('approve')}>
								{t('teamReview.approve')}
							</Button>
						</div>
					)}
				</section>
			)}
			<RunActivity
				run={run}
				actions={actions}
				error={error}
				activityBlocks={activityBlocks}
				dialogue={
					hasActivity ? (
						<>
							{activityDialogue}
							<ActivityBlocks blocks={activityBlocks} />
						</>
					) : null
				}
			/>
			{children}
			{result && (
				<div id={`${id}-answer`}>
					<RunDelivery
						sourceBlocks={activityBlocks}
						run={{ ...run, result }}
						title={title}
						answered={answered}
					/>
					{run.schedule_draft && capabilities?.scheduler_running_on_instance && (
						<Button
							variant="outline"
							onClick={() =>
								setDraft({ ...run.schedule_draft!, agentId: run.agent_id })
							}
						>
							{t('textInput.scheduleDraft')}
						</Button>
					)}
					{draft && (
						<CreateScheduleDialog
							open
							initial={draft}
							onOpenChange={(open) => {
								if (!open) setDraft(null);
							}}
						/>
					)}
					{run.revision_of && (
						<a className="text-sm underline" href={'#' + run.revision_of}>
							{t('run.previousDelivery')}
						</a>
					)}
				</div>
			)}
		</section>
	);
}
