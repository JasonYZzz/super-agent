import assert from 'node:assert/strict';
import test from 'node:test';

import { answerSources } from '../src/lib/answer-sources.ts';

function pair(name, input, text, state = 'success') {
	return [
		{ type: 'tool_call', id: name, name, input: JSON.stringify(input) },
		{ type: 'tool_result', id: name, name, state, output: [{ type: 'text', text }] },
	];
}

test('deduplicate links, keep labels and ignore unsafe links, images and code', () => {
	const entries = answerSources(
		'[项目](https://github.com/org/repo?utm_source=x) https://github.com/org/repo。\n' +
			'![图](https://img.example.com/i) https://user:pw@example.org https://example.com?token=secret \n' +
			'`https://example.com` [bad](javascript:void(0))\n```\nhttps://ignore.org\n```',
		[],
	);
	assert.deepEqual(
		entries.map((s) => [s.title, s.href]),
		[['项目', 'https://github.com/org/repo']],
	);
});
test('only paired successful reads, scoped to this answer', () => {
	const blocks = [
		...pair('Bash', {}, 'https://not-a-source.com'),
		...pair('read_source', { source: 'input' }, 'Text'),
		...pair('read_memory', { topic: '偏好' }, '---\nname: ABC\n---\n\n简短'),
		...pair('Read', { file_path: 'failed' }, 'error', 'error'),
		...pair('web_search', {}, '{"results":[{"title":"Site","url":"https://site.org/"}]}'),
		...pair(
			'publish_report',
			{ text: '## 来源清单\n1. 官方（example.com，官网）' },
			'{"path":"x"}',
		),
	];
	const result = answerSources('', blocks, {
		attachments: ['资料.txt'],
		result: { evidence: [{ source: 'goal', quote: '要求' }] },
	});
	assert.deepEqual(
		result.map((s) => s.title),
		['资料.txt', '偏好', 'Site', '官方', 'goal'],
	);
	assert.equal(result[1].excerpt, '简短');
	assert.equal(result[3].origin, 'report');
	assert.deepEqual(answerSources('', [blocks[3]]), []);
	assert.deepEqual(answerSources('你好', []), []);
});
