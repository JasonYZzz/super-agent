import type { CatalogItem } from './types';
import { getBaseUrl } from '@/api/client';
import type { PptChoice } from '@/api/runs';

export type Kind = 'deck' | 'layout' | 'brand' | 'style' | 'visual';
export interface Entry {
	key: string;
	kind: Kind;
	series?: 'dashi' | 'brandTheme';
	id: string;
	label: string;
	label_en?: string;
	summary: string;
	summary_en?: string;
	subject?: string;
	local?: boolean;
	poster?: string;
	pages?: string[];
	page_ratio?: number;
	cover?: string;
	palette?: string[];
	rendering?: string;
}
export interface StarterSelection {
	template?: Entry;
	visual?: Entry;
	free?: boolean;
}
export const emptySelection: StarterSelection = {};

export function samplePages(item: Entry | CatalogItem): string[] {
	const base = getBaseUrl() || window.location.href;
	if (item.pages?.length) return item.pages.map((path) => new URL(path, base).href);
	const sample = item.poster || item.cover;
	return sample ? [new URL(sample, base).href] : [];
}

export function launcherChoice(selection: StarterSelection): PptChoice {
	const { template, visual, free } = selection;
	if (!template && !visual && !free) return 'auto';
	return {
		template_keys: template ? [template.key] : [],
		visual_style: visual?.id ?? null,
	};
}
