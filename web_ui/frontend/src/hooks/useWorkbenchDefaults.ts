import { useMemo, useSyncExternalStore } from 'react';

import type { ChatModelConfig } from '@/api';
import { assistantScope } from '@/api/runs';

const event = 'workbench-defaults-changed';
function subscribe(notify: () => void) {
	window.addEventListener(event, notify);
	window.addEventListener('storage', notify);
	return () => {
		window.removeEventListener(event, notify);
		window.removeEventListener('storage', notify);
	};
}
type Preferences = { model?: ChatModelConfig | null };
function decode(raw: string | null): Preferences {
	try {
		return JSON.parse(raw ?? '{}') ?? {};
	} catch {
		return {};
	}
}
export function useWorkbenchDefaults() {
	const key = JSON.stringify(['workbench-defaults', ...assistantScope()]);
	const snapshot = () => localStorage.getItem(key);
	const raw = useSyncExternalStore(subscribe, snapshot);
	const values = useMemo(() => decode(raw), [raw]);
	function update(changes: Preferences) {
		localStorage.setItem(key, JSON.stringify({ ...decode(snapshot()), ...changes }));
		window.dispatchEvent(new Event(event));
	}
	return { model: values.model ?? null, update };
}
