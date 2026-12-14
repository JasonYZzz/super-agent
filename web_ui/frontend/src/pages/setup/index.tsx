import { CircleAlert, Loader2 } from 'lucide-react';
import { useState } from 'react';

import { healthApi } from '@/api';
import { ApiError, TIMEOUT_STATUS } from '@/api/client.ts';
import type { HealthResponse } from '@/api/types.ts';
import pocketPelican from '@/assets/images/pocket-pelican.webp';
import { Alert, AlertDescription } from '@/components/ui/alert.tsx';
import { Button } from '@/components/ui/button.tsx';
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
	CardTitle,
} from '@/components/ui/card.tsx';
import { Field, FieldDescription, FieldGroup, FieldLabel } from '@/components/ui/field.tsx';
import { Input } from '@/components/ui/input.tsx';
import { useTranslation } from '@/i18n/useI18n.ts';
import { formatApiErrorForAlert } from '@/lib/api-error.ts';
import { cn } from '@/lib/utils.ts';

interface Props {
	onComplete: () => void;
	className?: string;
}

/** Pull the failing subsystem names out of a 503 body, if it is a health report. */
function notReadyComponents(detail: string): string {
	try {
		const body = JSON.parse(detail) as HealthResponse;
		return Object.entries(body.components ?? {})
			.filter(([, status]) => status === 'not_ready')
			.map(([name]) => name)
			.join(', ');
	} catch {
		return '';
	}
}

export const SetupPage = ({ onComplete, className }: Props) => {
	const { t } = useTranslation();
	const [url, setUrl] = useState(() => localStorage.getItem('server_url') ?? '');
	const [username, setUsername] = useState(() => localStorage.getItem('username') ?? '');
	const [checking, setChecking] = useState(false);
	const [errorMsg, setErrorMsg] = useState('');

	const describeFailure = (e: unknown): string => {
		if (e instanceof ApiError) {
			// Status 0 means the request never reached a server at all.
			if (e.status === 0) return t('setup.errorUnreachable');
			if (e.status === TIMEOUT_STATUS) return t('setup.errorTimeout');
			// Something answered, but it has no /health — wrong address, or
			// a backend too old to have one.
			if (e.status === 404) return t('setup.errorNotAgentScope');
			if (e.status === 401 || e.status === 422) return t('setup.errorUnauthorized');
			if (e.status === 503) {
				const down = notReadyComponents(e.detail);
				return down ? `${t('setup.errorNotReady')}\n${down}` : t('setup.errorNotReady');
			}
		}
		// A 200 whose body will not parse as JSON: an SPA dev server or a
		// catch-all proxy answering with HTML, not our backend.
		if (e instanceof SyntaxError) return t('setup.errorNotAgentScope');
		return formatApiErrorForAlert(e);
	};

	const handleSubmit = async (e: React.FormEvent) => {
		e.preventDefault();
		const trimmedUrl = url.trim().replace(/\/+$/, '');
		const trimmedName = username.trim();

		setChecking(true);
		setErrorMsg('');
		try {
			// Persist only after the backend confirms both the address and
			// the username work, so a failed attempt cannot leave the app
			// holding a config that sends every later page into errors.
			const health = (await healthApi.check(
				trimmedUrl,
				trimmedName,
			)) as Partial<HealthResponse>;
			// Valid JSON that is not a health report means the address points
			// at some other service that happens to answer 200.
			if (typeof health.version !== 'string' || !health.components) {
				setErrorMsg(t('setup.errorNotAgentScope'));
				return;
			}
			localStorage.setItem('server_url', trimmedUrl);
			localStorage.setItem('username', trimmedName);
			onComplete();
		} catch (err) {
			setErrorMsg(describeFailure(err));
		} finally {
			setChecking(false);
		}
	};

	return (
		<div className="flex min-h-full items-center justify-center bg-canvas px-5 py-10 sm:px-8">
			<div className={cn('flex w-full max-w-[420px] flex-col', className)}>
				<div className="mb-8 flex flex-col items-center text-center">
					<img
						src={pocketPelican}
						alt=""
						width={56}
						height={56}
						className="mb-5 size-14 rounded-lg"
					/>
					<div className="text-[36px] font-normal leading-[1.2] tracking-[-0.02em] text-foreground">
						Super Agent
					</div>
					{/* The first screen used to be a bare form, which read as a
					    generic admin login. One line of positioning plus the
					    capability list tells a new user what they are about to
					    unlock without adding a marketing hero to a tool. */}
					<p className="mt-3 max-w-[380px] text-base leading-relaxed text-balance text-muted-foreground">
						{t('setup.tagline')}
					</p>
					<p className="mt-2 text-xs leading-relaxed text-text-tertiary">
						{t('setup.capabilities')}
					</p>
				</div>
				<Card className="gap-6">
					<CardHeader>
						<CardTitle className="text-[26px] font-normal leading-[1.25] tracking-[-0.0125em]">
							{t('setup.title')}
						</CardTitle>
						<CardDescription className="text-base leading-normal">
							{t('setup.description')}
						</CardDescription>
					</CardHeader>
					<CardContent>
						<form onSubmit={handleSubmit}>
							<FieldGroup className="gap-5">
								<Field>
									<FieldLabel htmlFor="server-url-input">
										{t('setup.serverUrl')}
									</FieldLabel>
									<Input
										id="server-url-input"
										type="url"
										placeholder={t('setup.serverUrlPlaceholder')}
										value={url}
										onChange={(e) => setUrl(e.target.value)}
										required
									/>
								</Field>
								<Field>
									<FieldLabel htmlFor="username-input">
										{t('setup.username')}
									</FieldLabel>
									<Input
										id="username-input"
										type="text"
										placeholder={t('setup.usernamePlaceholder')}
										value={username}
										onChange={(e) => setUsername(e.target.value)}
										required
									/>
								</Field>
								{errorMsg && (
									<Alert variant="destructive">
										<CircleAlert />
										<AlertDescription className="whitespace-pre-wrap">
											{errorMsg}
										</AlertDescription>
									</Alert>
								)}
								<Field>
									<Button type="submit" className="w-full" disabled={checking}>
										{checking && <Loader2 className="size-4 animate-spin" />}
										{checking ? t('setup.checking') : t('setup.submit')}
									</Button>
								</Field>
							</FieldGroup>
						</form>
					</CardContent>
				</Card>
				<FieldDescription className="mt-6 px-4 text-center leading-relaxed">
					{t('setup.hint')}
				</FieldDescription>
			</div>
		</div>
	);
};
