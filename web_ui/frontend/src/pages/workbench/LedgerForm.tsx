import { useState, type FormEvent } from 'react';

import { client } from '@/api/client';
import { runApi, type Run } from '@/api/runs';
import { Button } from '@/components/ui/button';
import { useTranslation } from '@/i18n/useI18n';

export function LedgerForm({ run, refresh }: { run: Run; refresh: () => void }) {
	const { t } = useTranslation();
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState('');
	async function record(e: FormEvent<HTMLFormElement>, role: string, operation: string) {
		e.preventDefault();
		const data = new FormData(e.currentTarget);
		const usage = Object.fromEntries(
			['model_calls', 'input_tokens', 'output_tokens', 'cache_input_tokens'].map((key) => [
				key,
				Number(data.get(key)),
			]),
		);
		setBusy(true);
		setError('');
		try {
			await client.post('/runs/' + run.id + '/assignments/' + role + '/ledger', {
				operation,
				reference: String(data.get('reference')).trim(),
				...usage,
			});
			const current = await runApi.get(run.id);
			if (current.state === 'waiting_reconciliation')
				await runApi.control(current, 'recheck', crypto.randomUUID());
		} catch (e) {
			setError(String(e));
		} finally {
			refresh();
			setBusy(false);
		}
	}
	return (
		<div className="w-full">
			{run.team?.members
				.filter((m) => m.state === 'unknown' && m.operation)
				.map((m) => (
					<details key={m.operation} className="my-1 rounded border p-3">
						<summary className="cursor-pointer">
							{t('desk.ledger')} · {m.name}
						</summary>
						<form
							className="mt-3 grid gap-2 sm:grid-cols-2"
							onSubmit={(e) => void record(e, m.role, m.operation!)}
						>
							<p className="break-all text-muted-foreground sm:col-span-2">
								{t('desk.operation')} {m.operation}
							</p>
							{[
								'reference',
								'model_calls',
								'input_tokens',
								'cache_input_tokens',
								'output_tokens',
							].map((field) => (
								<label key={field} className="grid gap-1">
									{t('desk.' + field)}
									<input
										name={field}
										required
										maxLength={field === 'reference' ? 160 : undefined}
										type={field === 'reference' ? 'text' : 'number'}
										min={0}
										max={field === 'model_calls' ? 1 : 100000000}
										step={1}
										className="rounded border bg-card p-1.5"
									/>
								</label>
							))}
							<Button disabled={busy} className="self-end justify-self-start">
								{t('desk.recordLedger')}
							</Button>
						</form>
					</details>
				))}
			{error && (
				<span role="alert" className="text-destructive">
					{error}
				</span>
			)}
		</div>
	);
}
