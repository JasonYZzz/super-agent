import { CircleAlert, Loader2, PlusCircle } from 'lucide-react';
import { useEffect, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import type { ContextConfig, InviteConfig, ReActConfig } from '@/api';
import {
	AgentFormFields,
	defaultAgentFormValues,
	type AgentFormValues,
	type AgentSection,
} from '@/components/form/AgentFormFields';
import { AvatarPicker } from '@/components/form/BotAvatar';
import type { SchemaFormValue } from '@/components/form/SchemaForm';
import { Alert, AlertDescription } from '@/components/ui/alert.tsx';
import { Button } from '@/components/ui/button';
import {
	Dialog,
	DialogContent,
	DialogFooter,
	DialogHeader,
	DialogTitle,
	DialogDescription,
	DialogTrigger,
} from '@/components/ui/dialog';
import { useAgents } from '@/hooks/useAgents';
import { useAgentSchema } from '@/hooks/useAgentSchema';
import { defaultAvatar, useBotAvatars } from '@/hooks/useBotAvatars';
import { formatApiErrorForAlert } from '@/lib/api-error';

interface Props {
	onCreated?: () => void;
	children: ReactNode;
}

export function AgentDialog({ onCreated, children }: Props) {
	const { create } = useAgents();
	const { t } = useTranslation();
	const { schema } = useAgentSchema();
	const [open, setOpen] = useState(false);
	const [role, setRole] = useState('custom');
	const [submitting, setSubmitting] = useState(false);
	const [values, setValues] = useState<AgentFormValues | null>(null);
	const avatars = useBotAvatars();
	const [choice, setChoice] = useState<string | null>(null);
	const [created, setCreated] = useState<string | null>(null);
	const [errorMsg, setErrorMsg] = useState('');

	useEffect(() => {
		if (open && schema && !values) {
			setValues(defaultAgentFormValues(schema));
		}
		if (!open) {
			setValues(null);
			setChoice(null);
			setCreated(null);
			setRole('custom');
			setErrorMsg('');
		}
	}, [open, schema, values]);

	const handleChange = (section: AgentSection, key: string, value: SchemaFormValue) => {
		setErrorMsg('');
		setValues((prev) =>
			prev ? { ...prev, [section]: { ...prev[section], [key]: value } } : prev,
		);
	};

	const handleSubmit = async () => {
		if (!values) return;
		const name = (values.identity.name as string | undefined)?.trim();
		if (!name) return;
		setErrorMsg('');
		setSubmitting(true);
		try {
			const id =
				created ??
				(
					await create(
						{
							name,
							system_prompt: values.identity.system_prompt as string | undefined,
							chat_config: {
								context_config: values.context_config as unknown as ContextConfig,
								react_config: values.react_config as unknown as ReActConfig,
								invite_config: values.invite_config as unknown as InviteConfig,
							},
						},
						{ silent: true },
					)
				).agent_id;
			setCreated(id);
			if (choice) await avatars.save(id, choice);
			setOpen(false);
			onCreated?.();
		} catch (e) {
			setErrorMsg(formatApiErrorForAlert(e));
		} finally {
			setSubmitting(false);
		}
	};

	const nameValid = !!(values?.identity.name as string | undefined)?.trim();

	return (
		<Dialog open={open} onOpenChange={setOpen}>
			<DialogTrigger asChild>{children}</DialogTrigger>
			<DialogContent className="flex max-h-[90dvh] flex-col w-[calc(100vw-2rem)] max-w-[500px] overflow-y-auto">
				<DialogHeader>
					<DialogTitle>{t('dialog-agent-create.title')}</DialogTitle>
					<DialogDescription className="sr-only">
						{t('dialog-agent-create.description')}
					</DialogDescription>
				</DialogHeader>
				<div className="-mx-2 min-h-0 overflow-y-auto overscroll-contain px-2">
					<AvatarPicker value={choice ?? defaultAvatar} onChange={setChoice} />
					{schema && values ? (
						<fieldset disabled={!!created}>
							<label className="mb-4 grid gap-1 text-sm">
								{t('people.role')}
								<select
									className="min-h-10 rounded-lg border px-2"
									value={role}
									onChange={(e) => {
										const next = e.target.value;
										setRole(next);
										if (next !== 'custom') {
											const description = t('people.' + next + 'Prompt');
											setValues({
												...values,
												identity: {
													...values.identity,
													name:
														!values.identity.name ||
														values.identity.name === t('people.' + role)
															? t('people.' + next)
															: values.identity.name,
													system_prompt: description,
												},
												invite_config: {
													...values.invite_config,
													invite_description: description,
												},
											});
										}
									}}
								>
									{['custom', 'research', 'writer', 'review'].map((r) => (
										<option key={r} value={r}>
											{t('people.' + r)}
										</option>
									))}
								</select>
							</label>
							<AgentFormFields
								schema={schema}
								values={values}
								onChange={handleChange}
							/>
						</fieldset>
					) : (
						<p className="text-muted-foreground text-sm">{t('common.loading')}</p>
					)}
				</div>
				{errorMsg && (
					<Alert variant="destructive">
						<CircleAlert />
						<AlertDescription className="whitespace-pre-wrap">
							{errorMsg}
						</AlertDescription>
					</Alert>
				)}
				<DialogFooter>
					<Button variant="ghost" onClick={() => setOpen(false)} disabled={submitting}>
						<CircleAlert className="size-3.5" />
						{t('common.cancel')}
					</Button>
					<Button
						onClick={handleSubmit}
						disabled={!nameValid || submitting || !schema || !values}
					>
						{submitting ? (
							<Loader2 className="size-3.5 animate-spin" />
						) : (
							<PlusCircle className="size-3.5" />
						)}
						{submitting ? t('common.creating') : t('common.create')}
					</Button>
				</DialogFooter>
			</DialogContent>
		</Dialog>
	);
}
