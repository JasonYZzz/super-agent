import { useId, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import { defaultAvatar, useBotAvatars } from '@/hooks/useBotAvatars';

function avatarUrl(id: string) {
	return import.meta.env.BASE_URL + 'bot-avatars/' + encodeURIComponent(id) + '.webp';
}

export function BotAvatar({
	agent,
	name,
	fallback = defaultAvatar,
	legacyIcon,
}: {
	agent: string;
	name: string;
	fallback?: string;
	legacyIcon?: ReactNode;
}) {
	const { library, enabled } = useBotAvatars();
	const [failed, setFailed] = useState('');
	const id = library?.choices[agent] ?? fallback;
	if (!enabled) return legacyIcon ?? null;
	if (
		failed === id ||
		(library && id !== defaultAvatar && !library.catalog.some((item) => item.id === id))
	)
		return (
			<span
				aria-hidden="true"
				className="inline-grid size-7 shrink-0 place-items-center rounded-full bg-muted"
			>
				{Array.from(name)[0]}
			</span>
		);
	return (
		<img
			alt=""
			className="size-7 shrink-0 rounded-full bg-white object-contain"
			src={avatarUrl(id)}
			onError={() => setFailed(id)}
		/>
	);
}

export function AvatarPicker({
	value,
	onChange,
}: {
	value: string;
	onChange: (id: string) => void;
}) {
	const { library } = useBotAvatars();
	const { t, i18n } = useTranslation();
	const group = useId();
	if (!library) return null;
	return (
		<fieldset className="mb-4">
			<legend className="mb-2 text-sm font-medium">{t('teamReview.avatar')}</legend>
			<div className="grid grid-cols-5 gap-2 sm:grid-cols-10">
				{library.catalog.map((item) => {
					const label = i18n.language.startsWith('zh') ? item.zh : item.en;
					return (
						<label key={item.id} title={label} className="relative cursor-pointer">
							<input
								type="radio"
								className="peer sr-only"
								name={group}
								aria-label={label}
								checked={value === item.id}
								onChange={() => onChange(item.id)}
							/>
							<img
								alt=""
								className="aspect-square w-full rounded-md border bg-white object-contain peer-checked:ring-2 peer-checked:ring-primary peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2"
								src={avatarUrl(item.id)}
							/>
						</label>
					);
				})}
			</div>
		</fieldset>
	);
}
