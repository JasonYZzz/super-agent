import { QueryClientProvider } from '@tanstack/react-query';
import { Onborda, OnbordaProvider } from 'onborda';
import { useMemo } from 'react';
import {
	createBrowserRouter,
	Navigate,
	RouterProvider,
	useLocation,
	useNavigate,
} from 'react-router-dom';
import { Toaster } from 'sonner';

import { Groups } from './pages/groups';
import { BotHome } from './pages/groups/BotHome';
import { MCPHubPage } from './pages/mcp';
import { SkillHubPage } from './pages/skill';
import { Workbench } from './pages/workbench';
import { RouteError } from '@/components/error/RouteError';
import { AppLayout } from '@/components/layout/AppLayout';
import { buildChatTour } from '@/components/tour/chatTourSteps';
import { TourCard } from '@/components/tour/TourCard';
import { UploadProvider } from '@/context/UploadContext';
import { useTranslation } from '@/i18n/useI18n';
import { queryClient } from '@/lib/query-client';
import { ChannelPage } from '@/pages/channel';
import { ChatPage } from '@/pages/chat';
import { KnowledgePage } from '@/pages/knowledge';
import { LegacyTaskRedirect } from '@/pages/runs';
import { SchedulePage } from '@/pages/schedule';
import { SetupPage } from '@/pages/setup';
import { VoiceProfilePage } from '@/pages/voice-profile';

function ConnectedLayout() {
	const location = useLocation();
	if (!localStorage.getItem('server_url'))
		return (
			<Navigate
				replace
				to="/setup"
				state={{ returnTo: location.pathname + location.search + location.hash }}
			/>
		);
	return <AppLayout />;
}

function SetupPageRoute() {
	const navigate = useNavigate();
	const location = useLocation();
	return (
		<>
			<div className="h-screen">
				<SetupPage
					onComplete={() => {
						queryClient.clear();
						navigate(location.state?.returnTo || '/', { replace: true });
					}}
				/>
			</div>
			<Toaster richColors position="top-right" />
		</>
	);
}

const router = createBrowserRouter([
	{
		element: <ConnectedLayout />,
		errorElement: <RouteError />,
		children: [
			{
				// Content-level boundary: a crash in a page replaces only
				// the Outlet area, so AppLayout (the icon rail / nav) stays
				// usable. The parent route keeps its own errorElement as a
				// last-resort catch-all for AppLayout/AppSidebar crashes.
				errorElement: <RouteError />,
				children: [
					{ path: '/', element: <Navigate to="/assistants" replace /> },
					{
						path: '/chat/:agentId?/:sessionId?/:memberId?',
						element: <ChatPage />,
					},
					{ path: '/tasks/:id', element: <LegacyTaskRedirect /> },
					...['/overview', '/tasks', '/assistants', '/attention', '/deliveries'].map(
						(path) => ({ path, element: <Workbench /> }),
					),
					{ path: '/bots/:aid', element: <BotHome /> },
					{ path: '/groups/:rid?', element: <Groups /> },
					{ path: '/schedule', element: <SchedulePage /> },
					{ path: '/channel', element: <ChannelPage /> },
					{
						path: '/credential',
						element: (
							<Navigate
								replace
								to="/assistants"
								state={{ settingsTab: 'credentials' }}
							/>
						),
					},
					{ path: '/mcp', element: <MCPHubPage /> },
					{ path: '/mcp/:hubId', element: <MCPHubPage /> },
					{ path: '/skill', element: <SkillHubPage /> },
					{ path: '/skill/:hubId', element: <SkillHubPage /> },
					{ path: '/knowledge', element: <KnowledgePage /> },
					{ path: '/knowledge/:kbId', element: <KnowledgePage /> },
					{ path: '/voice-profile', element: <VoiceProfilePage /> },
				],
			},
		],
	},
	{ path: '/setup', element: <SetupPageRoute />, errorElement: <RouteError /> },
]);

function App() {
	const { t } = useTranslation();
	const tours = useMemo(() => [buildChatTour(t)], [t]);

	return (
		<QueryClientProvider client={queryClient}>
			<OnbordaProvider>
				<Onborda
					steps={tours}
					cardComponent={TourCard}
					shadowOpacity="0.6"
					cardTransition={{ type: 'spring', duration: 0.4 }}
				>
					<UploadProvider>
						<RouterProvider router={router} />
					</UploadProvider>
					<Toaster richColors position="top-right" />
				</Onborda>
			</OnbordaProvider>
		</QueryClientProvider>
	);
}

export default App;
