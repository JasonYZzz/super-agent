import {
	BotMessageSquare,
	MessagesSquare,
	Compass,
	Languages,
	Settings,
	UsersRound,
} from 'lucide-react';
import { useOnborda } from 'onborda';
import { useContext } from 'react';
import { Link, useNavigate, useLocation } from 'react-router-dom';

import { ConversationSearch } from './ConversationSearch';
import pocketPelican from '@/assets/images/pocket-pelican.webp';
import { CHAT_TOUR_NAME } from '@/components/tour/chatTourSteps';
import {
	Sidebar,
	SidebarContent,
	SidebarFooter,
	SidebarGroup,
	SidebarHeader,
	SidebarMenu,
	SidebarMenuButton,
	SidebarMenuItem,
	useSidebar,
} from '@/components/ui/sidebar';
import { SettingsContext } from '@/context/SettingsContext';
import i18n from '@/i18n';
import { useTranslation } from '@/i18n/useI18n';
import { useGroupMode } from '@/pages/groups/data';
import { resourceMenu } from '@/pages/workbench/navigation';

export function AppSidebar() {
	const groups = useGroupMode();
	const { setOpen } = useContext(SettingsContext);
	const navigate = useNavigate();
	const { isMobile } = useSidebar();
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

	return (
		<Sidebar
			collapsible="none"
			className="app-rail w-[4.25rem]! shrink-0 border-r border-sidebar-border bg-rail! text-rail-foreground"
		>
			<SidebarHeader className="items-center">
				<img
					src={pocketPelican}
					alt="Super Agent"
					width={36}
					height={36}
					className="mt-1 size-9 rounded-md"
				/>
			</SidebarHeader>
			<SidebarContent>
				<nav aria-label={t('desk.navigation')}>
					<SidebarGroup className="items-center px-1">
						<SidebarMenu>
							{(!location.pathname.startsWith('/chat') || isMobile) && (
								<SidebarMenuItem>
									<ConversationSearch />
								</SidebarMenuItem>
							)}
							{[
								{
									to: '/chat',
									label: t('common.chat'),
									icon: BotMessageSquare,
									active: location.pathname.startsWith('/chat'),
								},
								{
									to: '/assistants',
									label: t('desk.assistants'),
									icon: UsersRound,
									active: [
										'/assistants',
										'/overview',
										'/tasks',
										'/attention',
										'/deliveries',
									].includes(location.pathname),
								},
								...(groups !== 'off'
									? [
											{
												to: '/groups',
												label: t('groups.title'),
												icon: MessagesSquare,
												active: location.pathname.startsWith('/groups'),
											},
										]
									: []),
							].map(({ to, label, icon: Icon, active }) => (
								<SidebarMenuItem key={to}>
									<SidebarMenuButton
										asChild
										isActive={active}
										tooltip={label}
										className="h-auto min-h-11 flex-col justify-center gap-1 px-1 py-2 text-[11px] leading-tight"
									>
										<Link
											to={to}
											aria-label={label}
											aria-current={active ? 'location' : undefined}
										>
											<Icon />
											<span className="max-w-full truncate">{label}</span>
										</Link>
									</SidebarMenuButton>
								</SidebarMenuItem>
							))}
						</SidebarMenu>
						<SidebarMenu
							className="mt-3 items-center border-t pt-3"
							aria-label={t('nav.groupCapabilities')}
						>
							{resourceMenu.map(({ path, label, icon: Icon, color }) => {
								const active =
									location.pathname === path ||
									location.pathname.startsWith(path + '/');
								return (
									<SidebarMenuItem key={path}>
										<SidebarMenuButton
											asChild
											isActive={active}
											tooltip={{ children: t(label), hidden: false }}
											className="size-11! justify-center rounded-lg"
										>
											<Link
												to={path}
												aria-label={t(label)}
												aria-current={active ? 'page' : undefined}
											>
												<Icon className={color} />
											</Link>
										</SidebarMenuButton>
									</SidebarMenuItem>
								);
							})}
						</SidebarMenu>
					</SidebarGroup>
				</nav>
			</SidebarContent>
			<SidebarFooter className="items-center">
				<SidebarMenu>
					<SidebarMenuItem>
						<SidebarMenuButton
							tooltip={{
								children: i18n.language.startsWith('zh')
									? t('common.switchToEn')
									: t('common.switchToZh'),
								hidden: false,
							}}
							aria-label={t(
								i18n.language.startsWith('zh')
									? 'common.switchToEn'
									: 'common.switchToZh',
							)}
							onClick={handleToggleLanguage}
							className="size-11! justify-center rounded-lg text-rail-foreground hover:text-sidebar-accent-foreground"
						>
							<Languages />
						</SidebarMenuButton>
					</SidebarMenuItem>
					<SidebarMenuItem>
						<SidebarMenuButton
							tooltip={{ children: t('tour.trigger'), hidden: false }}
							aria-label={t('tour.trigger')}
							onClick={handleStartTour}
							className="size-11! justify-center rounded-lg text-rail-foreground hover:text-sidebar-accent-foreground"
						>
							<Compass />
						</SidebarMenuButton>
					</SidebarMenuItem>
					<SidebarMenuItem>
						<SidebarMenuButton
							tooltip={{ children: t('common.settings'), hidden: false }}
							aria-label={t('common.settings')}
							onClick={() => setOpen(true)}
							className="size-11! justify-center rounded-lg text-rail-foreground hover:text-sidebar-accent-foreground"
						>
							<Settings />
						</SidebarMenuButton>
					</SidebarMenuItem>
				</SidebarMenu>
			</SidebarFooter>
		</Sidebar>
	);
}
