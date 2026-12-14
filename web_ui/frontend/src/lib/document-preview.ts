import DOMPurify from 'dompurify';

export const officeExtensions = ['doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx'];
export const isOffice = (name: string) => officeExtensions.includes(extension(name));
const MAX_OFFICE = 50 * 1024 * 1024;
const MAX_BYTES = 8 * 1024 * 1024;
const MAX_TEXT = 2 * 1024 * 1024;
const imageTypes: Record<string, string> = {
	png: 'image/png',
	jpg: 'image/jpeg',
	jpeg: 'image/jpeg',
	webp: 'image/webp',
	gif: 'image/gif',
};
const textTypes = new Set([
	'md',
	'markdown',
	'txt',
	'csv',
	'tsv',
	'log',
	'json',
	'yaml',
	'yml',
	'xml',
	'html',
	'htm',
]);

function extension(name: string) {
	return name.split('.').at(-1)?.toLowerCase() ?? '';
}

export function canPreview(name: string) {
	const ext = extension(name);
	return textTypes.has(ext) || Object.hasOwn(imageTypes, ext) || ext === 'pdf' || isOffice(name);
}

export type PreviewSource = (signal: AbortSignal) => Promise<Response | Blob>;
export type Preview =
	| { kind: 'office'; value: Blob; format: string }
	| { kind: 'text' | 'markdown' | 'html' | 'image' | 'pdf'; value: string };
export class PreviewTooLarge extends Error {}

async function readBlob(source: Blob | Response, limit: number) {
	if (source instanceof Blob) {
		if (source.size > limit) throw new PreviewTooLarge();
		return source;
	}
	const reader = source.body?.getReader();
	if (!reader) throw new Error('Empty response');
	const parts: ArrayBuffer[] = [];
	let size = 0;
	try {
		if (Number(source.headers.get('content-length')) > limit) throw new PreviewTooLarge();
		while (true) {
			const { value, done } = await reader.read();
			if (done) break;
			size += value.byteLength;
			if (size > limit) throw new PreviewTooLarge();
			parts.push(new Uint8Array(value).buffer);
		}
	} finally {
		await reader.cancel();
	}
	return new Blob(parts);
}

export async function wordText(file: Blob) {
	const { Unzip, UnzipInflate } = await import('fflate');
	const parts: Uint8Array<ArrayBuffer>[] = [];
	let size = 0;
	let finished = false;
	const archive = new Unzip((entry) => {
		if (entry.name !== 'word/document.xml' || finished) return;
		if ((entry.originalSize ?? 0) > MAX_TEXT) throw new PreviewTooLarge();
		entry.ondata = (error, data, final) => {
			if (error) throw error;
			size += data.length;
			if (size > MAX_TEXT) throw new PreviewTooLarge();
			parts.push(new Uint8Array(data));
			finished = final;
		};
		entry.start();
	});
	archive.register(UnzipInflate);
	const bytes = new Uint8Array(await file.arrayBuffer());
	for (let i = 0; i < bytes.length && !finished; i += 4096) {
		archive.push(bytes.subarray(i, i + 4096), i + 4096 >= bytes.length);
	}
	if (!finished) throw new Error('Missing document body');
	const xml = new DOMParser().parseFromString(await new Blob(parts).text(), 'application/xml');
	if (xml.querySelector('parsererror')) throw new Error('Invalid document body');
	return Array.from(xml.getElementsByTagNameNS('*', 'p'), (p) =>
		Array.from(p.getElementsByTagNameNS('*', 't'), (node) => node.textContent).join(''),
	).join('\n\n');
}

export async function readPreview(name: string, source: Blob | Response): Promise<Preview> {
	const ext = extension(name);
	if (isOffice(name))
		return { kind: 'office', format: ext, value: await readBlob(source, MAX_OFFICE) };
	const file = await readBlob(source, textTypes.has(ext) ? MAX_TEXT : MAX_BYTES);
	if (ext === 'pdf' || Object.hasOwn(imageTypes, ext)) {
		const blob = file.slice(0, file.size, ext === 'pdf' ? 'application/pdf' : imageTypes[ext]);
		return { kind: ext === 'pdf' ? 'pdf' : 'image', value: URL.createObjectURL(blob) };
	}
	const text = await file.text();
	if (ext === 'html' || ext === 'htm') {
		const body = DOMPurify.sanitize(text, {
			ALLOWED_TAGS: [
				'article',
				'section',
				'header',
				'footer',
				'main',
				'div',
				'span',
				'p',
				'h1',
				'h2',
				'h3',
				'h4',
				'h5',
				'h6',
				'br',
				'hr',
				'ul',
				'ol',
				'li',
				'table',
				'caption',
				'thead',
				'tbody',
				'tr',
				'td',
				'th',
				'strong',
				'b',
				'em',
				'i',
				'sup',
				'sub',
				'pre',
				'code',
				'blockquote',
				'details',
				'summary',
			],
			ALLOWED_ATTR: ['colspan', 'rowspan'],
			ALLOW_DATA_ATTR: false,
		});
		const head = `<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'"><style>:root{color-scheme:light dark}body{font:15px/1.7 system-ui,sans-serif;overflow-wrap:anywhere;margin:1.5rem auto;max-width:65ch;padding:0 1rem}table{border-collapse:collapse;display:block;overflow:auto}td,th{border:1px solid GrayText;padding:.3em .6em}pre{white-space:pre-wrap}</style>`;
		return { kind: 'html', value: head + body };
	}
	return { kind: ['md', 'markdown'].includes(ext) ? 'markdown' : 'text', value: text };
}
