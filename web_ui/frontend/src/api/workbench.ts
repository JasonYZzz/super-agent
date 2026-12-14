import { client } from './client';
import { type Run } from './runs';

export type WorkView = 'attention' | 'deliveries' | 'notifications' | 'tasks';
export interface WorkItem {
	run: Run;
	at: number;
	seq: number;
	notice?: string;
	read: boolean;
}
interface WorkPage {
	total?: number;
	items: WorkItem[];
	next: string | null;
	admin: boolean;
}
export const workbenchApi = {
	records: (view: WorkView, filters: Record<string, string>, before?: string) =>
		client.get<WorkPage>('/workbench/records', { view, ...filters, ...(before && { before }) }),
	read: (id: string, seq: number) =>
		client.post('/workbench/notifications/' + id + '/' + seq + '/read'),
};
export const taskPath = (run: Run) => `/chat/${run.agent_id}/${run.session_id}#${run.id}`;
