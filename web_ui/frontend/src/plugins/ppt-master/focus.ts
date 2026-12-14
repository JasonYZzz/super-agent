/**
 * Keyboard helpers of the cards: one tab stop for a group of choices, and
 * focus that lands on the next frame, after React has committed the node.
 */

import type { KeyboardEvent, RefObject } from 'react';

/**
 * Keyboard behaviour for a single-select group: one tab stop, and the arrow
 * keys move the choice (and the focus with it), the way a native radio group
 * or tab list behaves. `refs` holds the group's focusable nodes in order.
 */
export function useRoving(
	count: number,
	active: number,
	onMove: (index: number) => void,
	refs: RefObject<(HTMLElement | null)[]>,
) {
	return (event: KeyboardEvent<HTMLElement>) => {
		let next: number | null = null;
		if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = (active + 1) % count;
		else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp')
			next = (active - 1 + count) % count;
		else if (event.key === 'Home') next = 0;
		else if (event.key === 'End') next = count - 1;
		if (next === null || count === 0) return;
		event.preventDefault();
		onMove(next);
		refs.current[next]?.focus();
	};
}

/** Focus a node on the next frame, after React has committed it. */
export function focusSoon(target: HTMLElement | null | (() => HTMLElement | null)) {
	requestAnimationFrame(() => {
		const node = typeof target === 'function' ? target() : target;
		node?.focus();
	});
}
