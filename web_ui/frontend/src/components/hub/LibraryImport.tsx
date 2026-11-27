import { Upload } from 'lucide-react';
import { useState } from 'react';

import { client } from '@/api/client';
import { skillUploadForm } from '@/api/workspace';
import { MCPConfigForm } from '@/components/dialog/MCPConfigForm';
import { Button } from '@/components/ui/button';
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogFooter,
	DialogHeader,
	DialogTitle,
	DialogTrigger,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { useHarnessCapabilities } from '@/hooks/useHarnessCapabilities';
import { useTranslation } from '@/i18n/useI18n';

export function LibraryImport({
	kind,
	onImported,
}: {
	kind: 'skill' | 'mcp';
	onImported: () => Promise<void>;
}) {
	const { t } = useTranslation();
	const capabilities = useHarnessCapabilities();
	const [open, setOpen] = useState(false);
	const [busy, setBusy] = useState(false);
	const [files, setFiles] = useState<File[]>([]);
	const [error, setError] = useState('');
	const firstFile = files[0];
	const isZip = firstFile && !firstFile.webkitRelativePath && /\.zip$/i.test(firstFile.name);
	if (!capabilities.data?.library_import) return null;

	const changeOpen = (next: boolean) => {
		setOpen(next);
		setFiles([]);
		setError('');
	};
	const importSkill = async () => {
		setBusy(true);
		setError('');
		try {
			const form = isZip ? new FormData() : skillUploadForm(files, 'skill');
			if (isZip) form.append('archive', firstFile);
			await client.post('/skill/import', form, undefined, {
				silent: true,
			});
			await onImported();
			changeOpen(false);
		} catch (e) {
			setError((e as Error).message);
		} finally {
			setBusy(false);
		}
	};
	const title = t(kind === 'mcp' ? 'library.importMcp' : 'library.importSkill');
	return (
		<Dialog
			open={open}
			onOpenChange={(next) => {
				if (!busy) changeOpen(next);
			}}
		>
			<DialogTrigger asChild>
				<Button size="sm" variant="outline">
					<Upload />
					{title}
				</Button>
			</DialogTrigger>
			<DialogContent>
				<DialogHeader>
					<DialogTitle>{title}</DialogTitle>
					<DialogDescription>
						{t(kind === 'mcp' ? 'library.mcpHint' : 'library.skillHint')}
					</DialogDescription>
				</DialogHeader>
				{kind === 'mcp' ? (
					<MCPConfigForm
						formId="library-mcp-config"
						onBusyChange={setBusy}
						onAdd={async (clients) => {
							await client.post('/mcp/import', clients);
							await onImported();
						}}
						onDone={() => changeOpen(false)}
					/>
				) : (
					<div className="grid gap-3">
						{['folder', 'file'].map((mode) => (
							<label key={mode} className="grid gap-1 text-sm">
								{t(
									mode === 'folder'
										? 'panel.skill.pickFolder'
										: 'library.pickFile',
								)}
								<Input
									type="file"
									disabled={busy}
									{...(mode === 'folder'
										? { webkitdirectory: '' }
										: { accept: '.md,.zip,application/zip' })}
									onChange={(event) => {
										const selected = Array.from(event.target.files ?? []);
										if (selected.length) {
											setFiles(selected);
											setError('');
										}
										event.target.value = '';
									}}
								/>
							</label>
						))}
						{firstFile && (
							<p className="break-all text-sm">
								{firstFile.webkitRelativePath.split('/')[0] || firstFile.name}
								{firstFile.webkitRelativePath && (
									<> · {t('panel.skill.fileCount', { count: files.length })}</>
								)}
							</p>
						)}
						{error && (
							<p role="alert" className="text-sm text-destructive">
								{error}
							</p>
						)}
					</div>
				)}
				<DialogFooter>
					{kind === 'mcp' ? (
						<Button disabled={busy} type="submit" form="library-mcp-config">
							{title}
						</Button>
					) : (
						<Button disabled={busy || !files.length} onClick={importSkill}>
							{title}
						</Button>
					)}
				</DialogFooter>
			</DialogContent>
		</Dialog>
	);
}
