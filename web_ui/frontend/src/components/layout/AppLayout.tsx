import { ChevronRight } from 'lucide-react';
import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom';

import { ConversationSearchProvider } from './ConversationSearch';
import { SettingsDialog } from '@/components/dialog/SettingsDialog';
import { AppSidebar } from '@/components/layout/AppSidebar';
import { SidebarInset, SidebarProvider } from '@/components/ui/sidebar';
import { SettingsContext, type SettingsTab } from '@/context/SettingsContext';
import { DocumentDrawerContext } from '@/hooks/useDocumentDrawer';
import { useTranslation } from '@/i18n/useI18n';
import { resourceMenu, workPages } from '@/pages/workbench/navigation';

const splitScreen = window.matchMedia('(min-width: 1024px)');
function subscribeWidth(notify: () => void) {
	splitScreen.addEventListener('change', notify);
	return () => splitScreen.removeEventListener('change', notify);
}

export function AppLayout() {
	const { t } = useTranslation();
	const location = useLocation();
	const navigate = useNavigate();
	const { pathname } = location;
	const section =
		workPages.find(({ path }) => path === pathname) ??
		workPages.find(({ path }) => pathname.startsWith(path + '/'));
	const [tab, setTab] = useState<SettingsTab>();
	const trigger = useRef<HTMLElement | null>(null);
	// A bookmark or a link into chat can request a particular settings tab.
	useEffect(() => {
		if (!location.state?.settingsTab) return;
		const { settingsTab, ...state } = location.state;
		setTab(settingsTab);
		const { pathname, search, hash } = location;
		void navigate({ pathname, search, hash }, { replace: true, state });
	}, [location, navigate]);
	const openTab = (next: SettingsTab) => {
		if (!tab && document.activeElement instanceof HTMLElement) {
			const focused = document.activeElement;
			const menuTrigger = focused.closest('[role="menu"]')?.getAttribute('aria-labelledby');
			trigger.current = menuTrigger ? document.getElementById(menuTrigger) : focused;
		}
		setTab(next);
	};
	const setOpen = (next: boolean) =>
		next ? openTab(pathname.startsWith('/chat') ? 'models' : 'general') : setTab(undefined);
	const [visibleOutput, setVisibleOutput] = useState<string | null>(null);
	const [active, setActive] = useState<string | null>(null);
	const [path, setPath] = useState(pathname);
	if (path !== pathname) {
		setPath(pathname);
		setVisibleOutput(null);
		setActive(null);
	}
	const wide = useSyncExternalStore(subscribeWidth, () => splitScreen.matches);
	return (
		<SettingsContext.Provider
			value={{ open: !!tab, tab: tab ?? 'general', openTab, setOpen, trigger }}
		>
			<DocumentDrawerContext.Provider
				value={{ active, select: setActive, wide, visibleOutput, setVisibleOutput }}
			>
				<div className="app-shell h-dvh flex">
					<ConversationSearchProvider>
						<SidebarProvider className="h-full min-h-0">
							<AppSidebar />
							<SidebarInset className="flex-1 overflow-hidden bg-canvas text-foreground">
								{section &&
									section.path !== '/chat' &&
									!resourceMenu.some((item) => item.path === section.path) &&
									pathname !== '/assistants' && (
										<nav
											aria-label={t('desk.navigation')}
											className="flex min-h-11 shrink-0 items-center gap-2 border-b px-4 text-sm sm:px-8"
										>
											<Link
												className="inline-flex min-h-11 items-center text-muted-foreground hover:underline"
												to="/assistants"
											>
												{t('desk.assistants')}
											</Link>
											<ChevronRight size={14} />
											<span aria-current="page">{t(section.label)}</span>
										</nav>
									)}
								<div className="min-h-0 min-w-0 flex-1 overflow-hidden">
									<Outlet />
								</div>
							</SidebarInset>
							{!pathname.startsWith('/chat') && <SettingsDialog />}
						</SidebarProvider>
					</ConversationSearchProvider>
				</div>
			</DocumentDrawerContext.Provider>
		</SettingsContext.Provider>
	);
}
