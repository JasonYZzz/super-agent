import {
	type LucideIcon,
	AudioWaveform,
	BookText,
	Cable,
	Calendars,
	Files,
	Inbox,
	LibraryBig,
	ListChecks,
	PanelsTopLeft,
} from 'lucide-react';

import MCPSvg from '@/assets/images/mcp.svg?react';

interface MenuItem {
	path: string;
	label: string;
	icon: LucideIcon;
	detail?: string;
}
export interface MenuSection {
	title: string;
	items: MenuItem[];
}
export const workSection: MenuSection = {
	title: 'desk.work',
	items: [
		{
			path: '/overview',
			label: 'desk.overview',
			icon: PanelsTopLeft,
			detail: 'desk.overviewIntro',
		},
		{ path: '/tasks', label: 'desk.tasks', icon: ListChecks, detail: 'desk.tasksIntro' },
		{
			path: '/deliveries',
			label: 'desk.deliveries',
			icon: Files,
			detail: 'desk.deliveriesIntro',
		},
		{
			path: '/attention',
			label: 'desk.attention',
			icon: Inbox,
			detail: 'desk.attentionIntro',
		},
	],
};

export const resourceMenu = [
	{ path: '/schedule', label: 'common.schedule', icon: Calendars, color: 'text-domain-schedule' },
	{ path: '/channel', label: 'common.channel', icon: Cable, color: 'text-domain-channel' },
	{ path: '/skill', label: 'common.skill-hub', icon: BookText, color: 'text-domain-skill' },
	{ path: '/mcp', label: 'common.mcp-hub', icon: MCPSvg, color: 'text-domain-mcp' },
	{
		path: '/knowledge',
		label: 'common.knowledge',
		icon: LibraryBig,
		color: 'text-domain-knowledge',
	},
	{
		path: '/voice-profile',
		label: 'common.voiceProfile',
		icon: AudioWaveform,
		color: 'text-domain-voice',
	},
];
export const workPages = [
	{ path: '/chat', label: 'common.chat' },
	{ path: '/assistants', label: 'desk.assistants' },
	...workSection.items,
	...resourceMenu,
];
