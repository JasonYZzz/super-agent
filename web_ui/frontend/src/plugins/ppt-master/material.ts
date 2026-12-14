/**
 * Which material tier a card may use.
 *
 * Solid is the default and the floor: an opaque toolbar reads on any host.
 * The glass tier is earned at runtime, never assumed. The engine must support
 * `backdrop-filter`; the user must not have asked for less transparency or
 * more contrast; and the host must expose a theme the card can follow (this
 * host sets `color-scheme` on the root for light and dark). Any doubt falls
 * back to solid.
 */

import { useSyncExternalStore } from 'react';

const QUERIES = {
	transparency: '(prefers-reduced-transparency: reduce)',
	contrast: '(prefers-contrast: more)',
};

export type MaterialTier = 'solid' | 'glass';

/** The little a card needs from its window, so the tier logic stays testable without a DOM. */
export interface CardWindow {
	document: Document;
	matchMedia: (query: string) => MediaQueryList;
	CSS?: { supports: (property: string, value: string) => boolean };
	getComputedStyle: (element: Element) => { colorScheme: string };
	MutationObserver: typeof MutationObserver;
}

function supports(win: CardWindow, property: string, value: string) {
	const css = win.CSS;
	if (!css || typeof css.supports !== 'function') return false;
	return css.supports(property, value) || css.supports(`-webkit-${property}`, value);
}

function hostThemeKnown(win: CardWindow) {
	const scheme = win.getComputedStyle(win.document.documentElement).colorScheme;
	return scheme === 'light' || scheme === 'dark';
}

export function materialTier(win: CardWindow = globalThis as CardWindow): MaterialTier {
	if (!win.document || typeof win.matchMedia !== 'function') return 'solid';
	if (!supports(win, 'backdrop-filter', 'blur(1px)')) return 'solid';
	if (win.matchMedia(QUERIES.transparency).matches) return 'solid';
	if (win.matchMedia(QUERIES.contrast).matches) return 'solid';
	return hostThemeKnown(win) ? 'glass' : 'solid';
}

interface TierStore {
	subscribe: (listener: () => void) => () => void;
	getSnapshot: () => MaterialTier;
	getServerSnapshot: () => MaterialTier;
}

let store: TierStore | null = null;

/** A tiny external store so every mounted card switches tiers together. */
function tierStore(): TierStore {
	if (store) return store;
	const win = globalThis as CardWindow;
	let tier = materialTier(win);
	const listeners = new Set<() => void>();
	const recompute = () => {
		const next = materialTier(win);
		if (next === tier) return;
		tier = next;
		listeners.forEach((listener) => listener());
	};
	if (win.document && typeof win.matchMedia === 'function') {
		for (const query of Object.values(QUERIES)) {
			win.matchMedia(query).addEventListener?.('change', recompute);
		}
		// A theme switch in the host changes this attribute; follow it live.
		new win.MutationObserver(recompute).observe(win.document.documentElement, {
			attributes: true,
		});
	}
	store = {
		subscribe(listener) {
			listeners.add(listener);
			return () => listeners.delete(listener);
		},
		getSnapshot: () => tier,
		getServerSnapshot: () => 'solid',
	};
	return store;
}

export function useMaterialTier(): MaterialTier {
	const current = tierStore();
	return useSyncExternalStore(current.subscribe, current.getSnapshot, current.getServerSnapshot);
}
