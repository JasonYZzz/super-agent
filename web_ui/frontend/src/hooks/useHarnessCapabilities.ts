import { useQuery } from '@tanstack/react-query';

import { client, getBaseUrl, getUserId } from '@/api/client';
import type { PermissionMode } from '@/api/types';

interface HarnessCapabilities {
	projects?: boolean;
	local_projects?: boolean;
	group_protocol?: number;
	plugins?: string[];
	assistant_chat?: boolean;
	conversation_outputs?: boolean;
	message_edits?: boolean;
	role_delegation?: boolean;
	workbench?: boolean;
	assistant_workspace?: boolean;
	workbench_tasks?: boolean;
	bot_avatars?: boolean;
	core_runs?: boolean;
	managed_report?: boolean;
	session_permission_modes: PermissionMode[];
	live_permission_mode?: boolean;
	workspace_exports: boolean;
	agentic_memory?: boolean;
	library_import?: boolean;
	composer_references?: boolean;
	scheduler_running_on_instance: boolean;
	knowledge_base_enabled: boolean;
	persistent_confirmation_rules: boolean;
}

/** A plain AgentScope server has no harness extension and uses its native controls. */
export function useHarnessCapabilities() {
	return useQuery({
		queryKey: ['harness-capabilities', getBaseUrl(), getUserId()],
		queryFn: async () => {
			const schema = await client.get<{ 'x-harness'?: HarnessCapabilities }>('/openapi.json');
			return schema['x-harness'] ?? null;
		},
		staleTime: 60_000,
	});
}
