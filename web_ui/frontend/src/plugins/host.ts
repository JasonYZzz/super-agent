import { useCallback, useEffect, useMemo, useRef } from 'react';

import { PluginBridgeError, type PluginBridge, type PluginHost, type PluginSession } from './types';
import { client } from '@/api/client';
import type { ClientExternalToolResult } from '@/lib/client-external-tools';

interface SurfaceRefusal {
	ok: false;
	error: { code: string; message: string; status?: number; details?: unknown };
}
interface SurfaceServed<T> {
	ok: true;
	data: T;
}

interface HostCallbacks {
	onSubmit: (result: ClientExternalToolResult) => Promise<void>;
	onCancel?: () => void;
	cancelling: boolean;
}

function transportError(error: unknown): PluginBridgeError {
	if (error instanceof PluginBridgeError) return error;
	// 409 means the parked call is gone: another tab answered it or the reply was stopped.
	const stale = error instanceof Error && 'status' in error && error.status === 409;
	return new PluginBridgeError(
		stale ? 'stale_call' : 'unavailable',
		error instanceof Error ? error.message : String(error),
		stale ? 409 : 0,
	);
}

function safeDecode(value: string): string {
	try {
		return decodeURIComponent(value);
	} catch {
		return value;
	}
}

/**
 * The one object a plugin card is given. Cards never import the app's API
 * client, session state or navigation: everything goes through here, so the
 * same card can later run from a dynamically loaded bundle or a sandbox.
 */
export function usePluginHost(
	plugin: string,
	session: PluginSession,
	toolCall: PluginHost['toolCall'],
	callbacks: HostCallbacks,
): PluginHost {
	// Cards memoise on the host, so its identity follows the parked call, not the render;
	// the callbacks of the latest render are read when a card acts, never while rendering.
	const latest = useRef(callbacks);
	useEffect(() => {
		latest.current = callbacks;
	});

	const scope = useMemo(
		() => ({
			agent_id: session.agentId,
			session_id: session.sessionId,
			call_id: toolCall.id,
			reply_id: session.replyId,
		}),
		[session.agentId, session.sessionId, session.replyId, toolCall.id],
	);

	const invoke = useCallback<PluginBridge['invoke']>(
		async (cmd, args = {}) => {
			try {
				const response = await client.post<SurfaceServed<unknown> | SurfaceRefusal>(
					`/plugins/${encodeURIComponent(plugin)}/surface`,
					{ ...scope, cmd, args },
					undefined,
					{ silent: true },
				);
				if (!response.ok) {
					const { code, message, status, details } = response.error;
					throw new PluginBridgeError(code, message, status ?? 400, details ?? null);
				}
				return response.data;
			} catch (error) {
				throw transportError(error);
			}
		},
		[plugin, scope],
	);

	const hold = useCallback<PluginBridge['hold']>(async () => {
		try {
			await client.post(`/plugins/${encodeURIComponent(plugin)}/hold`, scope, undefined, {
				silent: true,
			});
		} catch (error) {
			throw transportError(error);
		}
	}, [plugin, scope]);

	const readFile = useCallback(
		(path: string, signal?: AbortSignal) =>
			client.stream(`/plugins/${encodeURIComponent(plugin)}/files`, {
				params: { ...scope, path },
				silent: true,
				signal,
			}),
		[plugin, scope],
	);
	const openFile = useCallback<PluginBridge['openFile']>(
		async (path) => {
			try {
				const response = await readFile(path);
				// A header carries ASCII only, so the service percent-encodes the real name.
				const named = response.headers.get('X-File-Name') || '';
				const name = (named ? safeDecode(named) : '') || path.split('/').pop() || 'export';
				const url = URL.createObjectURL(await response.blob());
				const anchor = document.createElement('a');
				anchor.href = url;
				anchor.download = name;
				anchor.click();
				setTimeout(() => URL.revokeObjectURL(url), 30000);
				return { ok: true };
			} catch (error) {
				return {
					ok: false,
					reason: error instanceof Error ? error.message : String(error),
				};
			}
		},
		[readFile],
	);

	return useMemo<PluginHost>(
		() => ({
			plugin,
			session,
			toolCall,
			bridge: { invoke, hold, openFile, readFile },
			submit: (result) =>
				latest.current.onSubmit(result as ClientExternalToolResult) as Promise<void>,
			cancel: () => latest.current.onCancel?.(),
			get cancelling() {
				return latest.current.cancelling;
			},
		}),
		[plugin, session, toolCall, invoke, hold, openFile, readFile],
	);
}
