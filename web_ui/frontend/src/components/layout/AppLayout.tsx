import { useState, useSyncExternalStore } from 'react';
import { Outlet, useLocation } from 'react-router-dom';

import { AppSidebar } from '@/components/layout/AppSidebar';
import { SidebarInset, SidebarProvider } from '@/components/ui/sidebar';
import { DocumentDrawerContext } from '@/hooks/useDocumentDrawer';

const splitScreen = window.matchMedia('(min-width: 1200px)');
function subscribeWidth(notify: () => void) {
	splitScreen.addEventListener('change', notify);
	return () => splitScreen.removeEventListener('change', notify);
}

export function AppLayout() {
	const { pathname } = useLocation();
	const [active, setActive] = useState<string | null>(null);
	const [path, setPath] = useState(pathname);
	if (path !== pathname) {
		setPath(pathname);
		setActive(null);
	}
	const wide = useSyncExternalStore(subscribeWidth, () => splitScreen.matches);
	return (
		<DocumentDrawerContext.Provider value={{ active, select: setActive, wide }}>
			<div className="app-shell h-screen flex">
				<SidebarProvider>
					<AppSidebar />
					<SidebarInset className="flex-1 overflow-hidden bg-canvas text-foreground">
						<Outlet />
					</SidebarInset>
				</SidebarProvider>
			</div>
		</DocumentDrawerContext.Provider>
	);
}
