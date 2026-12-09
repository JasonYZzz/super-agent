import {
	AudioWaveform,
	BookText,
	BotMessageSquare,
	Cable,
	Calendars,
	Compass,
	KeyRound,
	Languages,
	LibraryBig,
	UserRound,
	type LucideIcon,
} from 'lucide-react';
import { useOnborda } from 'onborda';
import { useNavigate, useLocation } from 'react-router-dom';

import MCPSvg from '@/assets/images/mcp.svg?react';
import pocketPelican from '@/assets/images/pocket-pelican.webp';
import { CHAT_TOUR_NAME } from '@/components/tour/chatTourSteps';
import {
	Sidebar,
	SidebarContent,
	SidebarFooter,
	SidebarGroup,
	SidebarGroupContent,
	SidebarGroupLabel,
	SidebarHeader,
	SidebarMenu,
	SidebarMenuButton,
	SidebarMenuItem,
} from '@/components/ui/sidebar';
import i18n from '@/i18n';
import { useTranslation } from '@/i18n/useI18n';
import { cn } from '@/lib/utils';

type Domain = 'mcp' | 'skill' | 'knowledge' | 'voice' | 'schedule' | 'channel';

const domainActive: Record<Domain, string> = {
	mcp: 'text-domain-mcp',
	skill: 'text-domain-skill',
	knowledge: 'text-domain-knowledge',
	voice: 'text-domain-voice',
	schedule: 'text-domain-schedule',
	channel: 'text-domain-channel',
};

interface NavItem {
	key: string;
	icon: LucideIcon | typeof MCPSvg;
	label: string;
	to: string;
	isActive: (pathname: string) => boolean;
	domain?: Domain;
}

export function AppSidebar() {
	const navigate = useNavigate();
	const location = useLocation();
	const { t } = useTranslation();
	const { startOnborda } = useOnborda();

	const handleStartTour = () => {
		if (!location.pathname.startsWith('/chat')) {
			// Page not mounted yet — leave a flag, navigate, and let the
			// ChatTourController auto-trigger after ChatPage mounts.
			sessionStorage.setItem('force_tour', '1');
			navigate('/chat');
		} else {
			startOnborda(CHAT_TOUR_NAME);
		}
	};

	const handleToggleLanguage = () => {
		const next = i18n.language.startsWith('zh') ? 'en' : 'zh';
		i18n.changeLanguage(next);
	};

	const p = location.pathname;

	// Two groups rather than one undifferentiated stack: "work" is where a
	// user spends the day, "capabilities" is what the agent may use. The
	// split is what lets a new user read the rail at all.
	const workItems: NavItem[] = [
		{
			key: 'chat',
			icon: BotMessageSquare,
			label: t('common.chat'),
			to: '/chat',
			isActive: (path) => path === '/chat' || path.startsWith('/chat/'),
		},
		{
			key: 'schedule',
			icon: Calendars,
			label: t('common.schedule'),
			to: '/schedule',
			isActive: (path) => path === '/schedule',
			domain: 'schedule',
		},
		{
			key: 'channel',
			icon: Cable,
			label: t('common.channel'),
			to: '/channel',
			isActive: (path) => path === '/channel',
			domain: 'channel',
		},
	];

	const capabilityItems: NavItem[] = [
		{
			key: 'skill',
			icon: BookText,
			label: t('common.skill-hub'),
			to: '/skill',
			isActive: (path) => path.startsWith('/skill'),
			domain: 'skill',
		},
		{
			key: 'credential',
			icon: KeyRound,
			label: t('common.credential'),
			to: '/credential',
			isActive: (path) => path === '/credential',
		},
		{
			key: 'mcp',
			icon: MCPSvg,
			label: t('common.mcp-hub'),
			to: '/mcp',
			// Stays lit while browsing a hub under /mcp/:hubId.
			isActive: (path) => path.startsWith('/mcp'),
			domain: 'mcp',
		},

		{
			key: 'knowledge',
			icon: LibraryBig,
			label: t('common.knowledge'),
			to: '/knowledge',
			isActive: (path) => path === '/knowledge',
			domain: 'knowledge',
		},
		{
			key: 'voice',
			icon: AudioWaveform,
			label: t('common.voiceProfile'),
			to: '/voice-profile',
			isActive: (path) => path === '/voice-profile',
			domain: 'voice',
		},
	];

	const renderItem = (item: NavItem) => {
		const Icon = item.icon;
		const active = item.isActive(p);
		return (
			<SidebarMenuItem key={item.key}>
				<SidebarMenuButton
					aria-label={item.label}
					tooltip={{ children: item.label, hidden: false }}
					isActive={active}
					onClick={() => navigate(item.to)}
					className={cn(
						'size-11! justify-center rounded-lg px-2 hover:text-sidebar-accent-foreground',
						// Colour-coded at rest, not only when active: if the hue
						// appeared on one icon at a time the rail would still
						// read as ten grey glyphs, and the hue would never
						// build the "MCP is blue" association it exists for.
						// The active item is carried by the accent pill behind
						// it, so it does not need the colour to stand out.
						item.domain ? domainActive[item.domain] : 'text-rail-foreground',
					)}
				>
					<Icon />
				</SidebarMenuButton>
			</SidebarMenuItem>
		);
	};

	return (
		<Sidebar
			collapsible="none"
			className="app-rail w-[var(--sidebar-width-icon)]! border-r border-sidebar-border bg-rail! text-rail-foreground"
		>
			<SidebarHeader>
				<img
					src={pocketPelican}
					alt="Super Agent"
					width={36}
					height={36}
					className="mt-1 size-9 rounded-md"
				/>
			</SidebarHeader>
			<SidebarContent>
				<SidebarGroup>
					<SidebarGroupLabel className="justify-center px-0 text-[10px] tracking-wide text-muted-foreground">
						{t('nav.groupWork')}
					</SidebarGroupLabel>
					<SidebarGroupContent>
						<SidebarMenu>{workItems.map(renderItem)}</SidebarMenu>
					</SidebarGroupContent>
				</SidebarGroup>
				<SidebarGroup>
					<SidebarGroupLabel className="sr-only">
						{t('nav.groupCapabilities')}
					</SidebarGroupLabel>
					<SidebarGroupContent>
						<SidebarMenu>{capabilityItems.map(renderItem)}</SidebarMenu>
					</SidebarGroupContent>
				</SidebarGroup>
			</SidebarContent>
			<SidebarFooter>
				<SidebarMenu>
					<SidebarMenuItem>
						<SidebarMenuButton
							tooltip={{
								children: i18n.language.startsWith('zh')
									? t('common.switchToEn')
									: t('common.switchToZh'),
								hidden: false,
							}}
							onClick={handleToggleLanguage}
							className="size-11! justify-center rounded-lg text-rail-foreground hover:text-sidebar-accent-foreground"
						>
							<Languages />
						</SidebarMenuButton>
					</SidebarMenuItem>
					<SidebarMenuItem>
						<SidebarMenuButton
							tooltip={{ children: t('tour.trigger'), hidden: false }}
							onClick={handleStartTour}
							className="size-11! justify-center rounded-lg text-rail-foreground hover:text-sidebar-accent-foreground"
						>
							<Compass />
						</SidebarMenuButton>
					</SidebarMenuItem>
					<SidebarMenuItem>
						<SidebarMenuButton
							tooltip={{ children: t('common.settings'), hidden: false }}
							isActive={location.pathname === '/setup'}
							onClick={() => navigate('/setup')}
							className="size-11! justify-center rounded-lg text-rail-foreground hover:text-sidebar-accent-foreground"
						>
							<UserRound />
						</SidebarMenuButton>
					</SidebarMenuItem>
				</SidebarMenu>
			</SidebarFooter>
		</Sidebar>
	);
}
