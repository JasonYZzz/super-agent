import { useQuery, useQueryClient } from '@tanstack/react-query';

import { useHarnessCapabilities } from './useHarnessCapabilities';
import { client } from '@/api/client';
import { assistantScope } from '@/api/runs';

export const defaultAvatar = 'shiba-inu-2';

interface AvatarLibrary {
	catalog: { id: string; zh: string; en: string; source: string }[];
	choices: Record<string, string>;
}

export function useBotAvatars() {
	const cache = useQueryClient();
	const enabled = !!useHarnessCapabilities().data?.bot_avatars;
	const key = ['bot-avatars', ...assistantScope()];
	const query = useQuery({
		queryKey: key,
		enabled,
		staleTime: 60_000,
		queryFn: () => client.get<AvatarLibrary>('/bot-avatars'),
	});
	async function save(agent: string, avatar: string) {
		await client.post('/bot-avatars/' + encodeURIComponent(agent), { avatar_id: avatar });
		cache.setQueryData<AvatarLibrary>(
			key,
			(old) => old && { ...old, choices: { ...old.choices, [agent]: avatar } },
		);
	}
	return { library: query.data, enabled, save };
}
