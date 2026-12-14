import type { ContentBlock, ToolCallBlock } from '@agentscope-ai/agentscope/message';

import type { Run } from '@/api/runs';

export type AnswerSource = {
	group: 'memory' | 'web' | 'files' | 'evidence';
	origin: 'answer' | 'report' | 'retrieved' | 'read' | 'quote';
	title: string;
	href?: string;
	host?: string;
	excerpt?: string;
};

function parse(text: string): unknown {
	try {
		return JSON.parse(text);
	} catch {
		return null;
	}
}

function field(value: unknown, key: string) {
	if (!value || typeof value !== 'object') return '';
	const part = (value as Record<string, unknown>)[key];
	return typeof part === 'string' ? part.trim() : '';
}

function webLink(raw: string) {
	if (!/^https?:\/\//i.test(raw) || /[\s\\]/.test(raw)) return;
	try {
		const url = new URL(raw);
		if (
			url.username ||
			url.password ||
			!url.hostname.includes('.') ||
			[...url.searchParams.keys()].some((k) =>
				/^(access_token|token|key|api[_-]?key|signature|x-amz-signature)$/i.test(k),
			)
		)
			return;
		for (const key of [...url.searchParams.keys()]) {
			if (/^(utm_|fbclid$|gclid$)/i.test(key)) url.searchParams.delete(key);
		}
		return url;
	} catch {
		return;
	}
}

// Only the final answer and its own successful, paired receipts are eligible.
// In particular, never turn shell commands, thought traces or arbitrary tool logs into citations.
export function answerSources(text: string, blocks: ContentBlock[], run?: Run) {
	const entries = new Map<string, AnswerSource>();
	function web(raw: string, title: string, origin: AnswerSource['origin'], excerpt?: string) {
		const url = webLink(raw);
		if (!url) return;
		const host = url.hostname.replace(/^www\./, '');
		const key = url.href;
		const previous = entries.get(key);
		entries.set(key, {
			group: 'web',
			host,
			href: key,
			title:
				previous?.title ||
				title.slice(0, 200) ||
				host + (url.pathname === '/' ? '' : url.pathname),
			origin: previous?.origin ?? origin,
			excerpt: previous?.excerpt || excerpt?.slice(0, 220),
		});
	}
	function links(markdown: string, origin: 'answer' | 'report') {
		const prose = markdown
			.replace(/(```|~~~)[\s\S]*?(?:\1|$)|`[^`\n]*`/g, ' ')
			.replace(
				/(!?)\[([^\]\n]*)\]\((https?:\/\/(?:[^\s()]|\([^()\s]*\))+)(?:\s+"[^"]*")?\)/gi,
				(_, image, title, raw) => {
					if (!image) web(raw, title, origin);
					return ' ';
				},
			);
		let section = false;
		for (const line of prose.split('\n')) {
			if (/^#{1,6}\s/.test(line)) section = /来源|参考|references|sources/i.test(line);
			const rest = line.replace(
				/https?:\/\/[^\s<>"'\u3000-\u303f\u4e00-\u9fff，。；：！？（）【】]+/gi,
				(raw) => {
					web(raw.replace(/[.,;:!?\])}*_]+$/, ''), '', origin);
					return ' ';
				},
			);
			// Older published reports sometimes list just domains in their bibliography.
			if (!section) continue;
			for (const match of rest.matchAll(
				/(?:^|[\s（(、，])((?:[\w-]+\.)+(?:com|org|io|cn|net|ai|dev|gov|edu|google)(?:\/[\w./-]+)?)(?=$|[\s)、，）：])/gi,
			)) {
				const label = rest
					.replace(/^\s*\d+[.)、]\s*/, '')
					.split(/[（(]/)[0]
					.trim();
				web('https://' + match[1], label, origin);
			}
		}
	}
	links(text, 'answer');
	const calls = new Map<string, ToolCallBlock>();
	for (const block of blocks) {
		if (block.type === 'tool_call') calls.set(block.id, block);
		if (block.type !== 'tool_result' || block.state !== 'success') continue;
		const call = calls.get(block.id);
		if (!call || call.name !== block.name) continue;
		const name = block.name;
		const raw = (
			typeof block.output === 'string'
				? block.output
				: block.output.find((b) => b.type === 'text')?.text
		)?.trim();
		if (!raw) continue;
		if (name === 'publish_report') {
			if (field(parse(raw), 'path')) links(field(parse(call.input), 'text'), 'report');
		} else if (name === 'read_memory') {
			const title = field(parse(call.input), 'topic');
			if (title)
				entries.set('memory:' + title, {
					group: 'memory',
					title,
					origin: 'read',
					excerpt: raw.replace(/^---[\s\S]*?\n---\s*/, '').slice(0, 240),
				});
		} else if (name === 'Read' || name === 'read_source') {
			const source = field(parse(call.input), name === 'Read' ? 'file_path' : 'source');
			if (
				!source ||
				(name === 'read_source' &&
					!/^(input(?:\/\d+)?$|workspace\/|output\/|revision\/material)/.test(source))
			)
				continue;
			const title = source.startsWith('output/')
				? raw.match(/^#\s+([^\n]+)/)?.[1]
				: /^input(\/\d+)?$/.test(source)
					? run?.attachments[Number(source.split('/')[1] || 1) - 1]
					: source.split(/[/\\]/).at(-1);
			const excerpt = name === 'Read' ? raw.replace(/^\s*\d+(?:\t|$)/gm, '').trim() : raw;
			if (excerpt && !entries.has('file:' + source))
				entries.set('file:' + source, {
					group: 'files',
					origin: 'read',
					title: title || source,
					excerpt: excerpt.slice(0, 200),
				});
		} else if (
			/(?:^|__)(?:web_?search|search_web|web_?fetch|fetch_url|weather_forecast|tavily_search|brave_web_search)$/i.test(
				name,
			)
		) {
			const payload = parse(raw);
			const results = Array.isArray(payload)
				? payload
				: (payload as { results?: unknown } | null)?.results;
			for (const item of Array.isArray(results) ? results : [payload]) {
				web(
					field(item, 'url') || field(item, 'link') || field(item, 'source'),
					field(item, 'title'),
					'retrieved',
					field(item, 'snippet'),
				);
			}
			if (/fetch/i.test(name))
				web(field(parse(call.input), 'url'), field(payload, 'title'), 'retrieved');
		}
	}
	for (const { source, quote } of run?.result?.evidence ?? []) {
		if (webLink(source)) web(source, '', 'quote', quote);
		else
			entries.set('quote:' + source + quote, {
				group: 'evidence',
				origin: 'quote',
				title: source,
				excerpt: quote,
			});
	}
	return [...entries.values()];
}
