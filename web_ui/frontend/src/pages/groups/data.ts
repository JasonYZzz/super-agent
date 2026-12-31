import { useQuery } from '@tanstack/react-query';

import type { ChatModelConfig } from '@/api';
import { client, ApiError } from '@/api/client';
import { assistantScope } from '@/api/runs';
import { useHarnessCapabilities } from '@/hooks/useHarnessCapabilities';
import i18n from '@/i18n';

export interface Member {
	id: string;
	name: string;
	agent_id: string;
	model: ChatModelConfig;
	model_source?: string;
	paused: boolean;
}
export interface Group {
	origin?: { agent_id: string; session_id: string };
	parent?: string;
	closed?: boolean;
	relay?: boolean;
	id: string;
	name: string;
	description: string;
	revision: number;
	mode: 'bot' | 'all' | 'mentions';
	default: string | null;
	members: Member[];
	position: number;
	archived: boolean;
	water: number;
	unread: boolean;
}
export interface Asset {
	id: string;
	name: string;
	type: string;
	size: number;
}
export interface Extensions {
	automations: boolean;
	scheduler: boolean;
	sharing: boolean;
	connectors: string[];
	remote: boolean;
	admin: boolean;
}
export interface Turn {
	origin?: string;
	decision?: 'answer' | 'decline' | 'insufficient';
	proposal?: string;
	kind?: string;
	parent_name?: string;
	blocked?: string;
	missing?: Record<string, string>;
	member_id: string;
	id: string;
	name: string;
	agent_id: string;
	text: string;
	version: number;
	state: string;
	attempt: number;
	error?: string;
	delivery?: Asset;
	action?: { id: string; kind: string; text: string };
	usage?: { input: number; output: number };
}
export interface Post {
	remote?: {
		link: string;
		id: string;
		name: string;
		text: string;
		answer?: string;
		state: string;
	}[];
	budget?: {
		enabled: boolean;
		used: number;
		max_steps: number;
		tokens: number;
		reserved?: number;
		cap: number;
		closed: boolean;
	};
	summaries?: {
		responded?: number;
		accepted?: number;
		id: string;
		state: string;
		missing?: Record<string, string>;
	}[];
	id: string;
	seq: number;
	text: string;
	created: number;
	assets: Asset[];
	turns: Turn[];
}
export interface Page {
	group: Group;
	items: Post[];
	more: boolean;
}
export interface Audience {
	targets: string[];
	route_digest: string;
	mentions: unknown[];
}
export const groups = '/workbench/groups';
export const roomPath = (id: string) => '/workbench/rooms/' + id;
export const groupKey = () => ['groups', ...assistantScope()];
export const requestId = () => crypto.randomUUID();
export function errorLabel(e: unknown) {
	if (!(e instanceof ApiError)) return String(e);
	if (e.detail.startsWith('{')) {
		try {
			const { members } = JSON.parse(e.detail);
			if (Array.isArray(members)) {
				return members
					.map(
						({ name, code }) =>
							name + ' · ' + i18n.t('groups.' + code, { defaultValue: String(code) }),
					)
					.join(' / ');
			}
		} catch {
			return e.detail;
		}
	}
	return i18n.t('groups.' + e.detail, { defaultValue: e.detail });
}
export function useCollaboration() {
	const caps = useHarnessCapabilities();
	return useQuery({
		queryKey: ['groupMode', ...assistantScope()],
		enabled: caps.data?.group_protocol === 1,
		staleTime: 15000,
		queryFn: () =>
			client.get<{
				groups: 'off' | 'on' | 'readonly';
				code?: boolean;
				multi_bot?: {
					write?: boolean;
					projects?: boolean;
					handoff?: boolean;
					operations?: boolean;
					channels?: boolean;
					sharing?: boolean;
					snapshots: boolean;
					knowledge: boolean;
					device_tokens: boolean;
				};
				collaboration?: number;
				extensions?: Extensions;
				assignments?: boolean;
				relay?: boolean;
			}>('/workbench/capabilities'),
	}).data;
}
export function useRoleDefaults() {
	const enabled = !!useCollaboration()?.multi_bot?.write;
	return (
		useQuery({
			queryKey: ['role-defaults', ...assistantScope()],
			enabled,
			queryFn: () =>
				client.get<Record<string, { model: string; type: string; effort?: string }>>(
					'/workbench/role-defaults',
				),
		}).data ?? {}
	);
}
export function useGroupMode() {
	return useCollaboration()?.groups ?? 'off';
}
export function useGroups() {
	const mode = useGroupMode();
	return useQuery({
		queryKey: groupKey(),
		enabled: mode !== 'off',
		queryFn: () => client.get<Group[]>(groups),
		refetchInterval: 15000,
	});
}
export function useActions(deliveries = false) {
	const mode = useGroupMode();
	return useQuery({
		queryKey: ['groupActions', ...assistantScope(), deliveries],
		enabled: mode !== 'off',
		queryFn: () =>
			client.get<{ room: string; post: string; name: string; state: string; id: string }[]>(
				deliveries ? '/workbench/group-deliveries' : '/workbench/group-actions',
			),
		refetchInterval: 5000,
	});
}

export function useRoomItems(rid: string) {
	const features = useCollaboration();
	return (
		useQuery({
			queryKey: [...groupKey(), 'roomItems', rid],
			enabled: !!features?.collaboration,
			queryFn: () =>
				client.get<import('./Collaboration').Item[]>('/workbench/items', { room_id: rid }),
			refetchInterval: 4000,
		}).data ?? []
	);
}
