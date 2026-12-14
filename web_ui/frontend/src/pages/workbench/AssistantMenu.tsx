import { ChevronRight } from 'lucide-react';
import { useEffect, type ReactNode } from 'react';
import { Link, useLocation } from 'react-router-dom';

import { workSection, type MenuSection } from './navigation';
import { useTranslation } from '@/i18n/useI18n';

function MenuGroup({ section }: { section: MenuSection }) {
	const { t } = useTranslation();
	return (
		<section>
			<h2 className="mb-3 text-lg font-medium">{t(section.title)}</h2>
			<div className="divide-y border-y">
				{section.items.map(({ path, label, icon: Icon, detail }) => (
					<Link
						key={path}
						to={path}
						className="group flex min-h-12 items-center gap-3 px-2 py-3 hover:bg-muted focus-visible:bg-muted"
					>
						<Icon size={18} className="shrink-0 text-muted-foreground" />
						<span className="grid flex-1 gap-1 text-sm font-medium">
							{t(label)}
							{detail && (
								<span className="text-xs font-normal leading-relaxed text-muted-foreground">
									{t(detail)}
								</span>
							)}
						</span>
						<ChevronRight size={15} className="text-muted-foreground" />
					</Link>
				))}
			</div>
		</section>
	);
}

export function AssistantMenu({ roster }: { roster: ReactNode }) {
	const { t } = useTranslation();
	const { hash } = useLocation();
	useEffect(() => {
		if (hash === '#roster') document.getElementById('roster')?.focus();
	}, [hash]);
	return (
		<>
			<header className="mb-7 flex flex-wrap items-center justify-between gap-4 border-b pb-5">
				<h1 className="text-3xl font-normal">{t('desk.assistants')}</h1>
			</header>
			<div className="grid items-start gap-8 lg:grid-cols-[minmax(0,1.65fr)_minmax(15rem,1fr)] lg:gap-12">
				<section className="min-w-0">
					<h2 id="roster" tabIndex={-1} className="mb-3 text-lg font-medium">
						{t('desk.roster')}
					</h2>
					{roster}
				</section>
				<MenuGroup section={workSection} />
			</div>
		</>
	);
}
