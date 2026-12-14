import type { Run } from '@/api/runs';
import { useTranslation } from '@/i18n/useI18n';

const zones = ['Z0', 'Z1', 'Z2', 'Z3', 'Z4', 'Z5', 'Z6'] as const;

/**
 * What the run's latest model request held, and what was summarized to make room. The service
 * reports numbers only: no message, summary or request text ever reaches this view. Each
 * compression is already a line of the record below, with its sizes.
 */
export function RunContextNote({ run }: { run: Run }) {
	const { t } = useTranslation();
	const context = run.context;
	if (!context) return null;
	const cap = context.route.cap || 1;
	const count = (value: number) => value.toLocaleString();
	const share = (value: number) => `${count(value)} · ${Math.round((value / cap) * 100)}%`;
	return (
		<div className="mb-4 border-b pb-4 text-xs text-muted-foreground">
			<p className="font-medium text-foreground">{t('run.context.title')}</p>
			<p className="mt-1 tabular-nums">
				{t('run.context.latest', {
					used: count(context.input_tokens),
					cap: count(cap),
					percent: Math.min(100, Math.round(context.ratio * 100)),
				})}
			</p>
			<dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5">
				{zones
					.filter((zone) => context.zones[zone] > 0)
					.map((zone) => (
						<div key={zone} className="contents">
							<dt>{t(`run.context.zones.${zone}`)}</dt>
							<dd className="text-right tabular-nums">
								{share(context.zones[zone])}
							</dd>
						</div>
					))}
			</dl>
			<p className="mt-2">
				{context.generation > 0
					? t('run.context.compressed', {
							count: count(context.generation),
							trimmed: count(context.trimmed),
							calls: count(context.spent?.summary_calls ?? 0),
						})
					: t('run.context.whole')}
				{context.factor > 1 &&
					` · ${t('run.context.factor', { factor: context.factor.toFixed(2) })}`}
			</p>
		</div>
	);
}
