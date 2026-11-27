import { useQuery } from '@tanstack/react-query';
import { Navigate, useParams } from 'react-router-dom';

import { runApi, assistantScope } from '@/api/runs';

/** Resolve bookmarks from the first release to their original conversation. */
export function LegacyTaskRedirect() {
	const { id } = useParams();
	const q = useQuery({
		queryKey: ['legacy-run', ...assistantScope(), id],
		queryFn: () => runApi.get(id!),
		enabled: !!id,
	});
	if (!id) return <Navigate to="/chat" replace />;
	if (q.error) return <p role="alert">{String(q.error)}</p>;
	return q.data ? (
		<Navigate replace to={'/chat/' + q.data.agent_id + '/' + q.data.session_id + '#' + id} />
	) : null;
}
