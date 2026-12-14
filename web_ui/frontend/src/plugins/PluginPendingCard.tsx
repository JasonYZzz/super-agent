import { CircleAlert, LoaderCircle } from 'lucide-react';
import { Suspense } from 'react';

import { usePluginHost } from './host';
import { pluginTool } from './registry';
import { Button } from '@/components/ui/button';
import { useTranslation } from '@/i18n/useI18n';
import type { PendingClientExternalToolProps } from '@/lib/client-external-tools';

/**
 * The `PendingComponent` of every plugin tool. It resolves the parked call to
 * its plugin's card and gives that card the one host object it may use.
 */
export function PluginPendingCard({
	toolCall,
	session,
	onSubmit,
	onCancel,
	cancelling,
}: PendingClientExternalToolProps) {
	const { t } = useTranslation();
	const tool = pluginTool(toolCall.name);
	const host = usePluginHost(
		tool?.plugin ?? '',
		session ?? { agentId: '', sessionId: '', replyId: '' },
		toolCall,
		{ onSubmit, onCancel, cancelling },
	);
	if (!tool || !session) {
		return (
			<section
				role="alert"
				className="w-full space-y-3 rounded-[12px] bg-card px-5 py-4 text-sm ring-1 ring-destructive/40"
			>
				<div className="flex items-start gap-2">
					<CircleAlert className="mt-0.5 size-4 shrink-0 text-destructive" />
					<div className="min-w-0">
						<h2 className="font-medium text-foreground">
							{t('plugins.unavailableTitle')}
						</h2>
						<p className="mt-1 break-all leading-5 text-muted-foreground">
							{t('plugins.unavailable', { name: toolCall.name })}
						</p>
					</div>
				</div>
				{onCancel ? (
					<div className="flex justify-end">
						<Button
							type="button"
							variant="outline"
							disabled={cancelling}
							onClick={onCancel}
						>
							{cancelling ? <LoaderCircle className="size-4 animate-spin" /> : null}
							{t('clientTools.cancel')}
						</Button>
					</div>
				) : null}
			</section>
		);
	}
	const Card = tool.Component;
	return (
		<Suspense
			fallback={
				<section
					role="status"
					className="flex w-full items-center gap-2 rounded-[12px] bg-card px-5 py-4 text-sm text-muted-foreground ring-1 ring-border"
				>
					<LoaderCircle className="size-4 shrink-0 animate-spin" />
					{t('plugins.loading')}
				</section>
			}
		>
			{/* A card belongs to one parked call: the next call starts over. */}
			<Card key={`${tool.plugin}:${toolCall.id}`} host={host} />
		</Suspense>
	);
}
