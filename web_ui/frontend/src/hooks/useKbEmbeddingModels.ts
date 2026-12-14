import { useQuery } from '@tanstack/react-query';

import { knowledgeBaseApi } from '@/api';
import type { KbEmbeddingProvider } from '@/api';
import { assistantScope } from '@/api/runs';

export const KB_EMBEDDING_MODELS_KEY = ['kb-embedding-models'];
const EMPTY: KbEmbeddingProvider[] = [];
export function useKbEmbeddingModels(enabled: boolean) {
	const query = useQuery({
		queryKey: [...KB_EMBEDDING_MODELS_KEY, ...assistantScope()],
		queryFn: () => knowledgeBaseApi.listEmbeddingModels(),
		enabled,
	});
	return {
		providers: query.data?.providers ?? EMPTY,
		policy: query.data?.policy ?? null,
		loading: query.isPending,
	};
}
