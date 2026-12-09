import { Check, ChevronDown, UserRoundKey } from 'lucide-react';

import type { PermissionMode } from '@/api/types';
import { Button } from '@/components/ui/button';
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuGroup,
	DropdownMenuItem,
	DropdownMenuLabel,
	DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { useTranslation } from '@/i18n/useI18n.ts';
import { cn } from '@/lib/utils.ts';

const PERMISSION_MODES: { value: PermissionMode }[] = [
	{ value: 'default' },
	{ value: 'accept_edits' },
	{ value: 'explore' },
	{ value: 'bypass' },
	{ value: 'dont_ask' },
];

interface Props extends Omit<React.ComponentPropsWithoutRef<typeof Button>, 'onChange' | 'value'> {
	side?: 'top' | 'bottom';
	className?: string;
	value?: PermissionMode;
	disabled?: boolean;
	allowedModes?: PermissionMode[];
	live?: boolean;
	onChange?: (value: PermissionMode) => void;
}

export function PermissionModeSelect({
	side = 'bottom',
	className,
	value,
	disabled,
	onChange,
	allowedModes,
	live = false,
	...props
}: Props) {
	const { t } = useTranslation();

	const displayLabel = value ? t(`permission-mode.${value}`) : t('permission-mode.placeholder');

	return (
		<DropdownMenu>
			<DropdownMenuTrigger asChild>
				<Button
					variant="outline"
					size="sm"
					className={cn('justify-between gap-1 font-normal', className)}
					disabled={disabled}
					tooltip={t('permission-mode.trigger-tooltip')}
					{...props}
				>
					<div className="flex flex-row items-center gap-x-2">
						<UserRoundKey />
						<span className="truncate">{displayLabel}</span>
					</div>
					<ChevronDown className="size-3.5 text-muted-foreground" />
				</Button>
			</DropdownMenuTrigger>
			<DropdownMenuContent side={side} align="start" className="min-w-48">
				<DropdownMenuGroup>
					<DropdownMenuLabel>{t('permission-mode.label')}</DropdownMenuLabel>
					{PERMISSION_MODES.filter(
						(mode) => !allowedModes || allowedModes.includes(mode.value),
					).map((mode) => (
						<Tooltip key={mode.value}>
							<TooltipTrigger asChild>
								<DropdownMenuItem
									aria-current={value === mode.value || undefined}
									onSelect={() => onChange?.(mode.value)}
								>
									{t(`permission-mode.${mode.value}`)}
									{value === mode.value && (
										<Check aria-hidden="true" className="ml-auto size-4" />
									)}
								</DropdownMenuItem>
							</TooltipTrigger>
							<TooltipContent side="right">
								{t(`permission-mode.${mode.value}-tooltip`)}
							</TooltipContent>
						</Tooltip>
					))}
				</DropdownMenuGroup>
				{live && (
					<p className="mt-1 max-w-64 border-t px-2 pt-2 pb-1 text-xs leading-relaxed text-muted-foreground">
						{t('permission-mode.liveHint')}
					</p>
				)}
			</DropdownMenuContent>
		</DropdownMenu>
	);
}
