import type { Msg } from '@agentscope-ai/agentscope/message';
import { useQuery, useQueryClient } from '@tanstack/react-query';

import { client } from '@/api/client';
import { assistantScope } from '@/api/runs';
import { useHarnessCapabilities } from '@/hooks/useHarnessCapabilities';

export type Thread = { id: string; agent_id: string; agent: string; title: string | null };
export type Project = {
	id: string;
	name: string;
	notes: string;
	root: string | null;
	managed: number;
	archived: number;
	sessions: Thread[];
};
export type Source = {
	agent_id: string;
	session_id: string;
	agent: string;
	run_id?: string;
	created: number;
};
export type Output = Source & {
	ref?: string;
	document_id?: string;
	parent_ref?: string;
	path: string;
	name: string;
	version: number;
	size?: number;
};
type Inventory = { files: Output[]; tasks: (Source & { title: string; state: string })[] };
const none: Project[] = [];

export function groupOutputs(files: Output[]) {
	const groups = new Map<string, Output[]>();
	for (const file of files) {
		const key = JSON.stringify([file.session_id, file.document_id ?? file.path]);
		const group = groups.get(key);
		if (group) group.push(file);
		else groups.set(key, [file]);
	}
	return [...groups.values()];
}
export function useProjects(session?: string | null) {
	const { data: caps } = useHarnessCapabilities();
	const cache = useQueryClient();
	const key = ['projects', ...assistantScope()];
	const query = useQuery({
		queryKey: key,
		enabled: !!caps?.projects,
		queryFn: () => client.get<Project[]>('/projects'),
		staleTime: 15000,
	});
	const projects = query.data ?? none;
	const current = projects.find((p) => p.sessions.some((s) => s.id === session));
	async function refresh() {
		await Promise.all([
			cache.invalidateQueries({ queryKey: key }),
			cache.invalidateQueries({ queryKey: ['project-outputs'] }),
			cache.invalidateQueries({ queryKey: ['project-content'] }),
		]);
	}
	async function move(agent_id: string, sid: string, project_id: string | null) {
		await client.post('/projects/sessions/' + sid, { agent_id, project_id });
		await refresh();
	}
	return {
		projects,
		current,
		refresh,
		move,
		enabled: !!caps?.projects,
		local: !!caps?.local_projects,
		query,
	};
}
export function useOutputs(
	agent: string | null,
	session: string | null,
	shared: boolean,
	enabled = true,
) {
	const { data: caps } = useHarnessCapabilities();
	return useQuery({
		queryKey: ['project-outputs', ...assistantScope(), agent, session, shared],
		enabled: !!(enabled && agent && session && caps?.projects),
		queryFn: ({ signal }) =>
			client.get<Inventory>(
				'/projects/outputs/' + session,
				{ agent_id: agent!, shared: String(shared) },
				{ signal, silent: true },
			),
		retry: false,
	});
}

// Associate only successful tool receipts with committed files in this session.
// A path in assistant prose never grants access or creates an attachment.
export function receiptPaths(messages: Msg[]) {
	const paths = new Map<string, string>();
	for (const m of messages) {
		if (m.role !== 'assistant') continue;
		for (const block of m.content) {
			if (
				block.type !== 'tool_result' ||
				!['publish_report', 'publish_file'].includes(block.name) ||
				block.state !== 'success'
			)
				continue;
			const raw =
				typeof block.output === 'string'
					? block.output
					: block.output.find((b) => b.type === 'text')?.text;
			if (!raw) continue;
			try {
				const { path } = JSON.parse(raw);
				if (typeof path === 'string') paths.set(path, m.id);
			} catch {
				continue;
			}
		}
	}
	return paths;
}
