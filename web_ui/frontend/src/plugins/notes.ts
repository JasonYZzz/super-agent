/**
 * Free text sent from the composer while a card waits.
 *
 * As in the plugin's original host, it never becomes a message: the waiting card takes it as a
 * note, in the words the user typed. A card listens while it has a round on screen.
 */

import type { ContentBlock } from '@agentscope-ai/agentscope/message';
import { useEffect } from 'react';

const listening = new Map<string, (text: string) => void>();

/** Hands the composer's text to the card of one parked call. False when no card can take it. */
export function passToCard(blocks: ContentBlock[], callId: string): boolean {
	const take = listening.get(callId);
	let text = '';
	for (const block of blocks) {
		if (block.type === 'text') text += block.text;
	}
	text = text.trim();
	if (!take || !text) return false;
	take(text);
	return true;
}

export function useCardNotes(
	callId: string,
	listeningNow: boolean,
	take: (text: string) => void,
): void {
	useEffect(() => {
		if (!listeningNow) return;
		listening.set(callId, take);
		return () => {
			if (listening.get(callId) === take) listening.delete(callId);
		};
	}, [callId, listeningNow, take]);
}
