import { useQuery } from '@tanstack/react-query';
import {
	useEffect,
	useId,
	useRef,
	useState,
	useSyncExternalStore,
	type Dispatch,
	type RefObject,
	type SetStateAction,
} from 'react';

import { skillApi, type MCPClientStatus, type Skill } from '@/api';
import { client, getBaseUrl, getUserId } from '@/api/client';
import { useTranslation } from '@/i18n/useI18n';
import {
	getClientExternalToolServerSnapshot,
	getClientExternalToolStoreSnapshot,
	getEnabledClientExternalToolNames,
	subscribeClientExternalToolStore,
} from '@/lib/client-external-tool-store';
import { CLIENT_EXTERNAL_TOOL_REGISTRY } from '@/lib/client-external-tools';

export interface ComposerResources {
	agentId: string;
	sessionId: string;
	skills: Skill[];
	mcps: MCPClientStatus[];
	skillsLoading: boolean;
	mcpsLoading: boolean;
	addSkillsFromLibrary: (ids: string[]) => Promise<Skill[]>;
}

type PickerKind = 'workspace' | 'capabilities';
type ReferenceKind = 'file' | 'folder' | 'skill' | 'plugin' | 'mcp' | 'client';
interface Reference {
	kind: ReferenceKind;
	label: string;
	value: string;
}
type PickOption =
	| { id: string; kind: 'browse'; label: string; path: string; detail?: string }
	| (Reference & { id: string; detail?: string; libraryId?: string });

interface Trigger {
	kind: PickerKind;
	start: number;
	end: number;
	query: string;
}
interface Directory {
	path: string;
	entries: { name: string; is_dir: boolean }[];
	truncated: boolean;
}

function getTrigger(value: string, start: number, end: number): Trigger | null {
	if (start !== end) return null;
	const match = /(?:^|\s)([@＠/／])([^\s@＠]*)$/u.exec(value.slice(0, start));
	if (!match) return null;
	const kind = '@＠'.includes(match[1]) ? 'workspace' : 'capabilities';
	if (kind === 'capabilities' && /[/／]/u.test(match[2])) return null;
	return { kind, start: start - match[1].length - match[2].length, end, query: match[2] };
}

const MODEL_LABEL: Record<ReferenceKind, string> = {
	file: 'Workspace file to read',
	folder: 'Workspace folder to inspect',
	skill: 'Skill to use',
	plugin: 'Plugin tool to use',
	mcp: 'MCP tool to use',
	client: 'Browser tool to use',
};

export function useComposerReferences({
	resources,
	value,
	setValue,
	textarea,
}: {
	resources?: ComposerResources;
	value: string;
	setValue: Dispatch<SetStateAction<string>>;
	textarea: RefObject<HTMLTextAreaElement | null>;
}) {
	const { t } = useTranslation();
	const listId = useId();
	const [trigger, setTrigger] = useState<Trigger | null>(null);
	const [folder, setFolder] = useState('');
	const [activeId, setActiveId] = useState<string>();
	const [references, setReferences] = useState<Reference[]>([]);
	const [installingSkill, setInstallingSkill] = useState<string | null>(null);
	const installInFlight = useRef(false);
	const [installError, setInstallError] = useState<string | null>(null);
	const directoryQuery = trigger?.kind === 'workspace' ? trigger.query : '';
	const [debouncedQuery, setDebouncedQuery] = useState('');
	useEffect(() => {
		const timeout = setTimeout(() => setDebouncedQuery(directoryQuery), 150);
		return () => clearTimeout(timeout);
	}, [directoryQuery]);
	const browserTools = useSyncExternalStore(
		subscribeClientExternalToolStore,
		getClientExternalToolStoreSnapshot,
		getClientExternalToolServerSnapshot,
	);
	const open = !!resources && !!trigger;
	const keys = ['composer', getBaseUrl(), getUserId(), resources?.agentId, resources?.sessionId];
	const params = { agent_id: resources?.agentId ?? '', session_id: resources?.sessionId ?? '' };
	const directory = useQuery({
		queryKey: [...keys, 'directory', folder, trigger?.query],
		enabled: open && trigger?.kind === 'workspace' && directoryQuery === debouncedQuery,
		queryFn: ({ signal }) =>
			client.get<Directory>(
				'/workspace/composer/directory',
				{ ...params, path: folder, q: trigger?.query ?? '' },
				{ silent: true, signal },
			),
		retry: false,
		staleTime: 0,
		gcTime: 0,
	});
	const library = useQuery({
		queryKey: [...keys.slice(0, 3), 'skill-library'],
		enabled: open && trigger?.kind === 'capabilities',
		queryFn: ({ signal }) => skillApi.list({ silent: true, signal }),
		retry: false,
		staleTime: 0,
	});
	const plugins = useQuery({
		queryKey: [...keys, 'tools'],
		enabled: open && trigger?.kind === 'capabilities',
		queryFn: ({ signal }) =>
			client.get<{ name: string; description: string }[]>(
				'/workspace/composer/tools',
				params,
				{ silent: true, signal },
			),
		retry: false,
	});

	const options: PickOption[] = [];
	if (open && trigger.kind === 'workspace') {
		if (folder && !trigger.query) {
			options.push({
				kind: 'browse',
				id: 'parent',
				label: t('composer.parent'),
				path: folder.split('/').slice(0, -1).join('/'),
			});
		}
		const listing = directory.data;
		if (listing) {
			if (!trigger.query) {
				options.push({
					id: 'current',
					kind: 'folder',
					label: folder || t('composer.root'),
					value: listing.path,
					detail: t('composer.useFolder'),
				});
			}
			for (const entry of listing.entries) {
				const relative = folder ? folder + '/' + entry.name : entry.name;
				if (entry.is_dir) {
					options.push({
						id: 'dir:' + relative,
						kind: 'browse',
						label: entry.name,
						path: relative,
						detail: t('composer.browseFolder'),
					});
				} else {
					options.push({
						id: 'file:' + relative,
						kind: 'file',
						label: entry.name,
						value: listing.path.replace(/\/$/, '') + '/' + entry.name,
					});
				}
			}
		}
	} else if (open && resources && trigger.kind === 'capabilities') {
		const add = (
			kind: ReferenceKind,
			name: string,
			detail?: string,
			label = name,
			libraryId?: string,
		) => {
			const needle = trigger.query.toLowerCase();
			if (
				[name, label, detail ?? '', t('composer.' + kind)].some((field) =>
					field.toLowerCase().includes(needle),
				)
			) {
				options.push({
					kind,
					id: kind + ':' + name,
					label,
					value: name,
					detail,
					libraryId,
				});
			}
		};
		const equipped = new Set(resources.skills.map((skill) => skill.name));
		for (const skill of resources.skills) add('skill', skill.name, skill.description);
		for (const skill of library.data ?? []) {
			if (skill.enabled && !equipped.has(skill.name))
				add(
					'skill',
					skill.name,
					skill.description,
					skill.display_name || skill.name,
					skill.id,
				);
		}
		for (const tool of plugins.data ?? []) add('plugin', tool.name, tool.description);
		for (const mcp of resources.mcps) {
			if (!mcp.is_healthy) continue;
			for (const tool of mcp.tools)
				add('mcp', tool.name, [mcp.name, tool.description].filter(Boolean).join(' · '));
		}
		const names = getEnabledClientExternalToolNames(
			resources.agentId,
			resources.sessionId,
			browserTools,
		);
		for (const tool of CLIENT_EXTERNAL_TOOL_REGISTRY) {
			if (names.includes(tool.name))
				add('client', tool.name, t(tool.displayDescriptionKey), t(tool.displayNameKey));
		}
		for (const tool of browserTools.customTools) {
			if (names.includes(tool.definition.name))
				add('client', tool.definition.name, tool.definition.description, tool.display_name);
		}
	}

	const index = Math.max(
		0,
		options.findIndex((option) => option.id === activeId),
	);
	const focusAt = (pos: number) => {
		requestAnimationFrame(() => {
			textarea.current?.focus();
			textarea.current?.setSelectionRange(pos, pos);
		});
	};
	const updateTrigger = (next: string, start: number, end: number) => {
		if (!resources || installInFlight.current) return;
		const match = getTrigger(next, start, end);
		if (!match || trigger?.start !== match.start || trigger.kind !== match.kind) setFolder('');
		if (!match || trigger?.query !== match.query || trigger.kind !== match.kind) {
			setActiveId(undefined);
			setInstallError(null);
		}
		setTrigger(match);
	};
	const show = (kind: PickerKind) => {
		const input = textarea.current;
		if (!resources || !input || installInFlight.current) return;
		setInstallError(null);
		const start = input.selectionStart;
		const end = input.selectionEnd;
		const previous = value.slice(0, start);
		const next = value.slice(end);
		const prefix = previous + (previous && !/\s$/u.test(previous) ? ' ' : '');
		const symbol = kind === 'workspace' ? '@' : '/';
		const updated = prefix + symbol + (next && !/^\s/u.test(next) ? ' ' : '') + next;
		setValue(updated);
		setFolder('');
		setActiveId(undefined);
		setTrigger(getTrigger(updated, prefix.length + 1, prefix.length + 1));
		focusAt(prefix.length + 1);
	};
	const choose = async (option: PickOption) => {
		if (!resources || !trigger || installInFlight.current) return;
		setInstallError(null);
		setActiveId(undefined);
		if (option.kind === 'browse') {
			const pos = trigger.start + 1;
			setValue(value.slice(0, pos) + value.slice(trigger.end));
			setTrigger({ ...trigger, end: pos, query: '' });
			setFolder(option.path);
			focusAt(pos);
			return;
		}
		if (option.libraryId) {
			installInFlight.current = true;
			setInstallingSkill(option.label);
			try {
				const equipped = await resources.addSkillsFromLibrary([option.libraryId]);
				if (!equipped.some((skill) => skill.name === option.value))
					throw new Error(t('composer.skillNameUnavailable'));
			} catch (error) {
				setInstallError(error instanceof Error ? error.message : String(error));
				return;
			} finally {
				installInFlight.current = false;
				setInstallingSkill(null);
			}
			if (!textarea.current) return;
		}
		setReferences((current) =>
			current.some((ref) => ref.kind === option.kind && ref.value === option.value)
				? current
				: [...current, option],
		);
		setValue((current) => current.slice(0, trigger.start) + current.slice(trigger.end));
		setTrigger(null);
		focusAt(trigger.start);
	};
	return {
		open,
		kind: trigger?.kind,
		folder,
		listId,
		references,
		setReferences,
		options,
		index,
		installingSkill,
		truncated: trigger?.kind === 'workspace' && directory.data?.truncated,
		loading:
			trigger?.kind === 'workspace'
				? directoryQuery !== debouncedQuery || directory.isFetching
				: library.isFetching ||
					plugins.isFetching ||
					resources?.skillsLoading ||
					resources?.mcpsLoading,
		error:
			trigger?.kind === 'workspace'
				? directory.error?.message
				: (installError ?? library.error?.message ?? plugins.error?.message),
		updateTrigger,
		show,
		choose,
		close: () => {
			if (installInFlight.current) return;
			setTrigger(null);
			setInstallError(null);
		},
		move: (delta: number) => {
			const next = options[(index + delta + options.length) % options.length];
			if (next) setActiveId(next.id);
		},
		messageText: (draft: string) =>
			references.length
				? [
						draft,
						references
							.map((ref) => MODEL_LABEL[ref.kind] + ': ' + JSON.stringify(ref.value))
							.join('\n'),
					]
						.filter(Boolean)
						.join('\n\n')
				: draft,
	};
}
