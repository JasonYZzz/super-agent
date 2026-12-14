/**
 * Development harness for the plugin cards.
 *
 * It mounts a card the way the chat does, but with a bridge that talks to a stand-in
 * surface (the real skill behind a tiny local HTTP server) and records everything the
 * card sends. `window.__harness` lets a browser test mount a card, read back its answers
 * and script what can fail. Nothing imports this file, so it is never bundled with the app:
 * open /src/plugins/harness/index.html on the dev server, with ?surface=<stand-in origin>.
 */
import type { ToolCallBlock } from '@agentscope-ai/agentscope/message';
import { createElement } from 'react';
import { createRoot } from 'react-dom/client';

import '@/index.css';

import { ConfirmCard, PreviewCard } from '../ppt-master/cards';
import {
	PluginBridgeError,
	type PluginBridge,
	type PluginHost,
	type PluginOpenResult,
} from '../types';
import { getClientExternalToolRegistration } from '@/lib/client-external-tools';

interface Services {
	/** Origin of the surface stand-in. */
	bridge: string;
	/** Holds an answer open for this many ms, so a test can click again while a send is in flight. */
	answerDelay: number;
	/** Rejects the next answer, like a transport that failed. */
	answerFail: boolean;
	/** Makes the next file open fail. */
	openFail: boolean;
}

interface Harness {
	ready: boolean;
	services: Services;
	answers: unknown[];
	opened: string[];
	held: string[];
	calls: { cmd: string; args: unknown }[];
	/** What the chat would do with text sent from its composer now: give it to the card, or
	 * send it on as a message. */
	compose(text: string): 'taken' | 'message';
	mount(view: 'confirm' | 'preview', input: Record<string, unknown>): void;
	unmount(): void;
}

declare global {
	interface Window {
		__harness: Harness;
	}
}

const answers: unknown[] = [];
const opened: string[] = [];
const held: string[] = [];
const calls: { cmd: string; args: unknown }[] = [];
const services: Services = {
	bridge: new URLSearchParams(window.location.search).get('surface') ?? window.location.origin,
	answerDelay: 0,
	answerFail: false,
	openFail: false,
};

let counter = 0;
let mounted = '';
let mountedTool = '';
const root = createRoot(document.getElementById('root')!);

async function surface(cmd: string, args: unknown): Promise<unknown> {
	const response = await fetch(`${services.bridge}/surface`, {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ cmd, args }),
	});
	const body = (await response.json()) as
		| { ok: true; data: unknown }
		| {
				ok: false;
				error: { code: string; message: string; status?: number; details?: unknown };
		  };
	if (!body.ok) {
		throw new PluginBridgeError(
			body.error.code,
			body.error.message,
			body.error.status ?? 400,
			body.error.details ?? null,
		);
	}
	return body.data;
}

function hostFor(view: 'confirm' | 'preview', input: Record<string, unknown>): PluginHost {
	const call: PluginHost['toolCall'] = {
		type: 'tool_call',
		id: `call-${++counter}`,
		name: view === 'confirm' ? 'ppt_master_confirm' : 'ppt_master_preview',
		input: JSON.stringify(input),
		state: 'submitted',
		created_at: new Date().toISOString(),
	};
	const bridge: PluginBridge = {
		async invoke(cmd, args = {}) {
			calls.push({ cmd, args });
			return surface(cmd, args);
		},
		async hold() {
			held.push(call.id);
		},
		async openFile(path): Promise<PluginOpenResult> {
			opened.push(path);
			return services.openFail ? { ok: false, reason: 'unavailable' } : { ok: true };
		},
	};
	return {
		plugin: 'ppt-master',
		session: { agentId: 'agent', sessionId: 'session', replyId: 'reply' },
		toolCall: call,
		bridge,
		submit: async (result) => {
			if (services.answerDelay) {
				await new Promise((resolve) => setTimeout(resolve, services.answerDelay));
			}
			if (services.answerFail) {
				services.answerFail = false;
				throw new Error('pending question settlement failed');
			}
			answers.push(result);
		},
		cancel: () => {},
		get cancelling() {
			return false;
		},
	};
}

window.__harness = {
	ready: true,
	services,
	answers,
	opened,
	held,
	calls,
	mount(view, input) {
		const host = hostFor(view, input);
		mounted = host.toolCall.id;
		mountedTool = host.toolCall.name;
		// As in the chat, a card is keyed by its parked call: the next call starts over.
		const card = createElement(view === 'confirm' ? ConfirmCard : PreviewCard, {
			host,
			key: host.toolCall.id,
		});
		root.render(card);
	},
	compose(text) {
		const now = new Date().toISOString();
		const blocks = [
			{
				id: `note-${counter}`,
				type: 'text' as const,
				text,
				created_at: now,
				finished_at: now,
			},
		];
		const registration = getClientExternalToolRegistration(mountedTool);
		if (!registration?.composerResult) return 'message';
		// The card having taken the text is `null`; anything else leaves it to the conversation.
		const result = registration.composerResult(blocks, { id: mounted } as ToolCallBlock);
		return result === null ? 'taken' : 'message';
	},
	unmount() {
		root.render(null);
	},
};
