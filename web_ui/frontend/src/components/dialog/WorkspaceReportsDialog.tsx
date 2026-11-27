import { useMutation, useQuery } from '@tanstack/react-query';
import { Download, Folder } from 'lucide-react';
import { useState } from 'react';

import { workspaceApi } from '@/api';
import { client, getBaseUrl, getUserId } from '@/api/client';
import { Button } from '@/components/ui/button';
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogHeader,
	DialogTitle,
	DialogTrigger,
} from '@/components/ui/dialog';
import { useTranslation } from '@/i18n/useI18n';
import { formatApiErrorForAlert } from '@/lib/api-error';

export function WorkspaceReportsDialog({
	agentId,
	sessionId,
}: {
	agentId: string | null;
	sessionId: string | null;
}) {
	const { t } = useTranslation();
	const [open, setOpen] = useState(false);
	const root = `artifacts/${sessionId}`;
	const listing = useQuery({
		queryKey: ['workspace-reports', getBaseUrl(), getUserId(), agentId, sessionId],
		queryFn: () => workspaceApi.directories(agentId!, sessionId!, root, true),
		enabled: open && !!agentId && !!sessionId,
		staleTime: 0,
	});
	const download = useMutation({
		mutationFn: async (name: string) => {
			const params = { agent_id: agentId!, session_id: sessionId!, path: root + '/' + name };
			const { token } = await client.post<{ token: string }>(
				'/workspace/files/download-token',
				undefined,
				params,
			);
			const response = await client.stream('/workspace/files', {
				params: { ...params, token, download: 'true' },
			});
			const url = URL.createObjectURL(await response.blob());
			const link = document.createElement('a');
			link.href = url;
			link.download = name;
			link.click();
			window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
		},
	});
	return (
		<Dialog open={open} onOpenChange={setOpen}>
			<DialogTrigger asChild>
				<Button variant="secondary" size="sm" disabled={!agentId || !sessionId}>
					<Folder />
					{t('reports.title')}
				</Button>
			</DialogTrigger>
			<DialogContent>
				<DialogHeader>
					<DialogTitle>{t('reports.title')}</DialogTitle>
					<DialogDescription>{t('reports.description')}</DialogDescription>
				</DialogHeader>
				{listing.isPending ? (
					<p>{t('common.loading')}</p>
				) : listing.isError ? (
					<p role="alert">{formatApiErrorForAlert(listing.error)}</p>
				) : listing.data.entries.length === 0 ? (
					<p>{t('reports.empty')}</p>
				) : (
					<ul className="max-h-80 overflow-auto">
						{listing.data.entries.map((file) => (
							<li key={file.name} className="flex items-center gap-2 py-2">
								<span className="min-w-0 flex-1 break-all font-mono text-xs">
									{file.name}
								</span>
								<span className="text-xs">{file.size_bytes} B</span>
								<Button
									size="sm"
									variant="outline"
									disabled={download.isPending}
									onClick={() => download.mutate(file.name)}
								>
									<Download />
									{t('reports.download')}
								</Button>
							</li>
						))}
					</ul>
				)}
			</DialogContent>
		</Dialog>
	);
}
