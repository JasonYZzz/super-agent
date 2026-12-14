import { ChevronDown, KeyRound, Ban, Check } from 'lucide-react';

import type { ChatModelConfig } from '@/api';
import { Button } from '@/components/ui/button';
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuGroup,
	DropdownMenuItem,
	DropdownMenuLabel,
	DropdownMenuPortal,
	DropdownMenuSeparator,
	DropdownMenuSub,
	DropdownMenuSubContent,
	DropdownMenuSubTrigger,
	DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { findChatModelCard, useAvailableModels } from '@/hooks/useAvailableModels';
import { useTranslation } from '@/i18n/useI18n.ts';
import { cn } from '@/lib/utils';
import { credentialLabel } from '@/utils/common';

interface Props extends Omit<React.ComponentPropsWithoutRef<typeof Button>, 'onChange' | 'value'> {
	side?: 'top' | 'bottom';
	plainTrigger?: boolean;
	value?: ChatModelConfig | null;
	/**
	 * Called when the user selects a model, or — when `allowClear` is true —
	 * clears the selection (in which case `null` is emitted).
	 */
	onChange?: (value: ChatModelConfig | null) => void;
	onAddCredential?: () => void;
	/** Override the trigger label shown when no model is selected. */
	placeholder?: string;
	/**
	 * When true, append a "clear selection" item to the dropdown that emits
	 * `null` via `onChange`. Used by the fallback selector.
	 */
	allowClear?: boolean;
	/** Override the label of the "clear selection" item. */
	clearLabel?: string;
}

export function LlmSelect({
	value,
	onChange,
	onAddCredential,
	placeholder,
	allowClear = false,
	clearLabel,
	side = 'bottom',
	plainTrigger = false,
	className,
	...props
}: Props) {
	const { groups, loading, error } = useAvailableModels();
	const { t } = useTranslation();
	// Credentials whose model list failed to load come back with an empty
	// `models` array; drop them so they don't render empty submenus
	const groupEntries = Object.entries(groups)
		.map(([type, items]) => [type, items.filter((i) => i.models.length > 0)] as const)
		.filter(([, usable]) => usable.length > 0);
	const hasOptions = groupEntries.length > 0;

	const isSelected = (id: string, name: string, modelClass: string) =>
		value?.credential_id === id &&
		value.model === name &&
		(!value.model_class || value.model_class === modelClass);
	const handleSelect = (
		type: string,
		credentialId: string,
		model: string,
		modelClass: string,
	) => {
		// Re-selecting the active model must preserve its configured parameters.
		if (isSelected(credentialId, model, modelClass)) return;
		onChange?.({
			type,
			credential_id: credentialId,
			model,
			model_class: modelClass,
			parameters: {},
		});
	};

	const displayLabel = (() => {
		if (!value?.model) {
			return loading ? t('llm-select.loading') : (placeholder ?? t('llm-select.placeholder'));
		}
		const label = findChatModelCard(groups, value)?.label ?? value.model;
		const providers = Object.values(groups).flat();
		if (!loading && !error && !providers.some((p) => p.credential.id === value.credential_id))
			return t('llm-select.missingCredential', { model: label });
		const matching = providers.filter((p) =>
			p.models.some(
				(card) =>
					card.name === value.model &&
					(!value.model_class || card.model_class === value.model_class),
			),
		);
		const current = matching.find((p) => p.credential.id === value.credential_id);
		return matching.length > 1 && current
			? label + ' · ' + credentialLabel(current.credential)
			: label;
	})();

	return (
		<DropdownMenu>
			<DropdownMenuTrigger asChild>
				<Button
					title={displayLabel}
					variant={plainTrigger ? 'ghost' : 'outline'}
					size="sm"
					className={cn(
						'justify-between gap-1 font-normal',
						plainTrigger &&
							'min-w-0 shrink rounded-full border-0 px-2 text-muted-foreground focus-visible:underline focus-visible:underline-offset-4 focus-visible:ring-0 focus-visible:ring-offset-0',
						className,
					)}
					{...props}
				>
					<span className="truncate">{displayLabel}</span>
					{!plainTrigger && <ChevronDown className="size-3.5 text-muted-foreground" />}
				</Button>
			</DropdownMenuTrigger>
			<DropdownMenuContent
				side={side}
				align={plainTrigger ? 'end' : 'start'}
				className="min-w-48 max-h-72 overflow-y-auto"
			>
				{!loading && !hasOptions ? (
					<div className="px-2 py-3 text-center text-sm text-muted-foreground">
						<p className="font-medium">{t('llm-select.empty.title')}</p>
						<p className="text-xs mt-1">{t('llm-select.empty.description')}</p>
					</div>
				) : (
					groupEntries.map(([type, usable], idx) => {
						const isSingle = usable.length === 1;
						return (
							<DropdownMenuGroup key={type}>
								{idx > 0 && <DropdownMenuSeparator />}
								<DropdownMenuLabel>
									{type.replace(/_credential$/, '')}
								</DropdownMenuLabel>
								{isSingle
									? usable[0].models.map((m) => (
											<DropdownMenuItem
												key={`${m.model_class}:${m.name}`}
												onSelect={() =>
													handleSelect(
														type,
														usable[0].credential.id,
														m.name,
														m.model_class,
													)
												}
											>
												{m.label}
												{isSelected(
													usable[0].credential.id,
													m.name,
													m.model_class,
												) && (
													<Check aria-hidden className="ml-auto size-4" />
												)}
											</DropdownMenuItem>
										))
									: usable.map(({ credential, models }) => (
											<DropdownMenuSub key={credential.id}>
												<DropdownMenuSubTrigger>
													{credentialLabel(credential)}
												</DropdownMenuSubTrigger>
												<DropdownMenuPortal>
													<DropdownMenuSubContent className="max-h-60 overflow-y-auto">
														{models.map((m) => (
															<DropdownMenuItem
																key={`${m.model_class}:${m.name}`}
																onSelect={() =>
																	handleSelect(
																		type,
																		credential.id,
																		m.name,
																		m.model_class,
																	)
																}
															>
																{m.label}
																{isSelected(
																	credential.id,
																	m.name,
																	m.model_class,
																) && (
																	<Check
																		aria-hidden
																		className="ml-auto size-4"
																	/>
																)}
															</DropdownMenuItem>
														))}
													</DropdownMenuSubContent>
												</DropdownMenuPortal>
											</DropdownMenuSub>
										))}
							</DropdownMenuGroup>
						);
					})
				)}
				<DropdownMenuSeparator />
				{allowClear && (
					<DropdownMenuItem onSelect={() => onChange?.(null)} disabled={!value}>
						<Ban className="size-4" />
						<span>{clearLabel ?? t('llm-select.clear')}</span>
					</DropdownMenuItem>
				)}
				{onAddCredential && (
					<DropdownMenuItem onSelect={onAddCredential}>
						<KeyRound className="size-4" />
						<span>{t('settings.credentials')}</span>
					</DropdownMenuItem>
				)}
			</DropdownMenuContent>
		</DropdownMenu>
	);
}
