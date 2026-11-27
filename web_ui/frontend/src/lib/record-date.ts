/** The SQL record envelope serializes UTC without an offset. Other stores can send an offset. */
export function recordDate(value: string): Date {
	const naive = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?$/.test(value);
	return new Date(naive ? value + 'Z' : value);
}
