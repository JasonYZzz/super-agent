import { useQuery } from '@tanstack/react-query';

import { credentialApi, modelApi } from '@/api';
import type { ChatModelConfig, CredentialView, ModelCard } from '@/api';

export interface CredentialWithModels {
	credential: CredentialView;
	models: ModelCard[];
}

/** Sessions persisted by older clients can store the model class in the provider field. */
export function findChatModelCard(
	groups: Record<string, CredentialWithModels[]>,
	config: ChatModelConfig | null | undefined,
) {
	if (!config) return null;
	for (const items of Object.values(groups)) {
		const item = items.find(({ credential }) => credential.id === config.credential_id);
		if (item)
			return (
				item.models.find(
					(m) =>
						m.name === config.model &&
						(!config.model_class || config.model_class === m.model_class),
				) ?? null
			);
	}
	return null;
}

/**
 * Fetches all credentials and their available models, grouped by provider type.
 * Provider type is read from `credential.data.type`.
 * A failed catalogue request leaves that credential without model options.
 *
 * DashScope uses one model list per credential. Other providers share a list
 * across credentials of the same type. All pickers share the query cache.
 */
async function fetchGroups(): Promise<Record<string, CredentialWithModels[]>> {
	const { credentials } = await credentialApi.list();
	const result: Record<string, CredentialWithModels[]> = {};
	const byProvider = new Map<string, ReturnType<typeof modelApi.list>>();

	const entries = await Promise.all(
		credentials.map(async (credential) => {
			const type = credential.data.type as string | undefined;
			if (!type) return;
			const credentialId = type === 'dashscope_credential' ? credential.id : undefined;
			const key = credentialId ? `${type}:${credentialId}` : type;
			let request = byProvider.get(key);
			if (!request) {
				request = modelApi.list(type, credentialId);
				byProvider.set(key, request);
			}
			const { models } = await request.catch(() => ({ models: [] as ModelCard[] }));
			return {
				type,
				credential,
				// Newest releases first; unknown dates last, then model name.
				models: [...models].sort((a, b) => {
					const byReleaseDate = (b.release_date ?? '').localeCompare(
						a.release_date ?? '',
					);
					return (
						byReleaseDate ||
						b.name.localeCompare(a.name, undefined, { numeric: true })
					);
				}),
			};
		}),
	);
	for (const entry of entries) {
		if (entry) {
			const { type, credential, models } = entry;
			(result[type] ??= []).push({ credential, models });
		}
	}

	return result;
}

/**
 * Cache key for the grouped model list. Exported so a credential change —
 * which moves what these groups contain — can invalidate it.
 */
const EMPTY_GROUPS: Record<string, CredentialWithModels[]> = {};
export const AVAILABLE_MODELS_KEY = ['available-models'];

export function useAvailableModels() {
	const { data, isPending, error } = useQuery({
		queryKey: AVAILABLE_MODELS_KEY,
		queryFn: fetchGroups,
	});

	return {
		groups: data ?? EMPTY_GROUPS,
		loading: isPending,
		error: error as Error | null,
	};
}
