import { useQueryClient } from '@tanstack/react-query';
import { Download } from 'lucide-react';
import { useEffect, useState } from 'react';
import { toast } from 'sonner';

import { errorLabel, roomPath, type Asset } from './data';
import { client } from '@/api/client';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { useTranslation } from '@/i18n/useI18n';
export function FileLink({
	file,
	rid,
	operation,
}: {
	file: Asset;
	rid: string;
	operation?: string;
}) {
	const { t } = useTranslation();
	const cache = useQueryClient();
	const [preview, setPreview] = useState<{ url: string; text: string } | null>(null);
	useEffect(
		() => () => {
			if (preview) URL.revokeObjectURL(preview.url);
		},
		[preview],
	);
	async function open() {
		try {
			const blob = await (await client.stream(roomPath(rid) + '/assets/' + file.id)).blob();
			setPreview({
				url: URL.createObjectURL(blob),
				text: file.type.startsWith('text/') ? await blob.text() : '',
			});
			if (operation) {
				await client.post(roomPath(rid) + '/deliveries/' + operation + '/read', {});
				void cache.invalidateQueries({ queryKey: ['groupActions'] });
			}
		} catch (e) {
			toast.error(errorLabel(e));
		}
	}
	return (
		<>
			<button
				className="my-1 inline-flex max-w-full items-center gap-2 rounded-lg border bg-background px-3 py-2 text-sm text-foreground"
				onClick={() => void open()}
			>
				<Download size={15} />
				<span className="truncate">{file.name}</span>
			</button>
			{preview && (
				<Dialog open onOpenChange={() => setPreview(null)}>
					<DialogContent aria-describedby={undefined}>
						<DialogTitle className="truncate">{file.name}</DialogTitle>
						{preview.text ? (
							<pre className="max-h-[55dvh] overflow-auto whitespace-pre-wrap">
								{preview.text}
							</pre>
						) : (
							<img className="max-h-[55dvh]" alt={file.name} src={preview.url} />
						)}
						<a className="underline" download={file.name} href={preview.url}>
							{t('groups.download')}
						</a>
					</DialogContent>
				</Dialog>
			)}
		</>
	);
}
