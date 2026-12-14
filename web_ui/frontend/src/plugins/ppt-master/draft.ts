/**
 * Unsubmitted card input, staged locally as the user types so an unexpected
 * reload or a closed card does not take the typing with it.
 *
 * The project draft is the durable copy: the card writes it through the
 * skill on “保存并稍后继续”, and another session offers it back. This staging
 * only covers the same browser profile, and only for the same session,
 * project and version, so a changed recommendation or a redrawn page never
 * picks up stale words by accident (that case goes through the project
 * draft, which names what moved).
 */

type StagedDraft = Record<string, unknown>;

const memory = new Map<string, StagedDraft>();
const PREFIX = 'ppt-master:draft:v1:';
const MAX_BYTES = 256 * 1024;
const MAX_AGE_MS = 30 * 24 * 3600 * 1000;

interface DraftScope {
	session?: { id?: string };
	project: string;
	view: string;
	stage?: string | number;
	revision?: string;
}

export const draftKey = (detail: DraftScope) =>
	`${detail.session?.id}|${detail.project}|${detail.view}|${detail.stage ?? ''}|${detail.revision ?? ''}`;

/** Key for a preview card: the same purpose over the same pages. */
export const previewDraftKey = (detail: DraftScope, purpose: string, pages: number[]) =>
	draftKey({ ...detail, view: 'preview', stage: purpose, revision: pages.join(',') });

function storage(): Storage | null {
	try {
		return globalThis.localStorage || null;
	} catch {
		return null; // blocked storage: the in-memory copy still covers a remount
	}
}

export function readDraft(key: string): StagedDraft | null {
	if (memory.has(key)) return memory.get(key) ?? null;
	const store = storage();
	if (!store) return null;
	try {
		const raw = store.getItem(PREFIX + key);
		if (!raw) return null;
		const entry = JSON.parse(raw) as { at?: number; draft?: StagedDraft };
		if (
			!entry ||
			typeof entry.draft !== 'object' ||
			!entry.draft ||
			Date.now() - Number(entry.at) > MAX_AGE_MS
		) {
			store.removeItem(PREFIX + key);
			return null;
		}
		memory.set(key, entry.draft);
		return entry.draft;
	} catch {
		return null;
	}
}

export function writeDraft(key: string, draft: StagedDraft) {
	memory.set(key, draft);
	const store = storage();
	if (!store) return;
	try {
		const raw = JSON.stringify({ at: Date.now(), draft });
		if (raw.length > MAX_BYTES) {
			store.removeItem(PREFIX + key);
			return;
		}
		store.setItem(PREFIX + key, raw);
	} catch {
		// quota or private mode: the memory copy still covers a remount
	}
}

export function clearDraft(key: string) {
	memory.delete(key);
	const store = storage();
	if (!store) return;
	try {
		store.removeItem(PREFIX + key);
	} catch {
		// nothing to do
	}
}
