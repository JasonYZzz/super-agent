import type { ContentBlock } from '@agentscope-ai/agentscope/message';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import {
	containsCredential,
	assistantClientTools,
	assistantScope,
	runApi,
	terminal,
	type Run,
	type PptChoice,
} from '@/api/runs';
import { useDocumentDrawer } from '@/hooks/useDocumentDrawer';
import { useHarnessCapabilities } from '@/hooks/useHarnessCapabilities';

export function useAssistantTurns(agent: string | null, session: string | null, enabled: boolean) {
	const cache = useQueryClient();
	const drawer = useDocumentDrawer();
	const { data: capabilities } = useHarnessCapabilities();
	const queryKey = ['assistant-turns', ...assistantScope(), session];
	const q = useQuery({
		queryKey,
		enabled: !!session && enabled,
		queryFn: async () => {
			const cached = cache.getQueryData<Run[]>(queryKey) ?? [];
			const rows = await runApi.list(session!);
			let size = rows.length;
			while (size === 100) {
				const cursor = rows[rows.length - 1].id;
				const index = cached.findIndex((r) => r.id === cursor);
				if (index >= 0) return [...rows, ...cached.slice(index + 1)];
				const next = await runApi.list(session!, cursor);
				rows.push(...next);
				size = next.length;
			}
			return rows;
		},
		refetchInterval: (query) =>
			query.state.data?.some((row) => !terminal(row.state)) ? 1000 : 5000,
	});
	const active = q.data?.find((r) => !terminal(r.state));
	async function send(
		blocks: ContentBlock[],
		draftFiles: WeakMap<ContentBlock, File>,
		modelTypes: string[],
		pptTemplate?: PptChoice,
	) {
		if (!session || !agent) throw new Error('缺少会话');
		if (
			blocks.some(
				(b) => b.type === 'text' && !draftFiles.has(b) && containsCredential(b.text),
			)
		) {
			toast.error('请通过本条报告回复中的密钥框提交凭据。');
			throw new Error('需要通过密钥框提交');
		}
		const preview = capabilities?.conversation_outputs
			? (drawer?.visibleOutput ?? undefined)
			: undefined;
		const textParts: string[] = [];
		const attachments: { asset: string; filename: string; model_media_type?: string }[] = [];
		for (const block of blocks) {
			const file = draftFiles.get(block);
			if (file) {
				const mime = file.type.toLowerCase();
				const supported = modelTypes.some(
					(t) => t === mime || (t.endsWith('/*') && mime.startsWith(t.slice(0, -1))),
				);
				const { asset, filename } = await runApi.upload(file);
				attachments.push({
					asset,
					filename,
					...(mime && supported && !mime.startsWith('text/')
						? { model_media_type: mime }
						: {}),
				});
			} else if (block.type === 'text') {
				textParts.push(block.text);
			} else {
				toast.error('请在当前会话重新添加附件');
				throw new Error('附件已失效');
			}
		}
		const text = textParts.join('\n');
		const key = JSON.stringify(['assistant-pending', ...assistantScope(), session]);
		const tools = assistantClientTools(agent, session);
		const serialized = JSON.stringify([text, attachments, tools, pptTemplate, preview]);
		const previous = JSON.parse(sessionStorage.getItem(key) ?? 'null') as {
			serialized: string;
			request_id: string;
			reply_to?: string;
		} | null;
		const pending =
			previous?.serialized === serialized
				? previous
				: { serialized, request_id: crypto.randomUUID(), reply_to: active?.id };
		sessionStorage.setItem(key, JSON.stringify(pending));
		try {
			const row = await runApi.message({
				...tools,
				ppt_template: pptTemplate,
				preview_ref: preview,
				agent_id: agent,
				session_id: session,
				text,
				attachments,
				request_id: pending.request_id,
				reply_to: pending.reply_to,
			});
			sessionStorage.removeItem(key);
			cache.setQueryData<Run[]>(queryKey, (old) => [
				row,
				...(old ?? []).filter((r) => r.id !== row.id),
			]);
		} catch (err) {
			if (err && typeof err === 'object' && 'status' in err && Number(err.status) < 500)
				sessionStorage.removeItem(key);
			throw err;
		} finally {
			void q.refetch();
		}
	}
	return {
		turns: q.data ?? [],
		active,
		send,
		refresh: q.refetch,
		pending: q.isPending,
		error: q.isError,
	};
}
