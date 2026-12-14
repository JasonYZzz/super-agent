import { useContext, type ReactNode } from 'react';
import { Link } from 'react-router-dom';

import { getBaseUrl, getUserId } from '@/api/client';
import { DeskModel } from '@/components/select/DeskModel';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { SettingsContext, type SettingsTab } from '@/context/SettingsContext';
import { useWorkbenchDefaults } from '@/hooks/useWorkbenchDefaults';
import { useTranslation } from '@/i18n/useI18n';
import { CredentialPanel } from '@/pages/credential';

export function SettingsDialog({ models, advanced }: { models?: ReactNode; advanced?: ReactNode }) {
	const { open, setOpen, tab, openTab, trigger } = useContext(SettingsContext);
	const { t } = useTranslation();
	const defaults = useWorkbenchDefaults();
	return (
		<Dialog open={open} onOpenChange={setOpen}>
			<DialogContent
				aria-describedby={undefined}
				className={tab === 'credentials' ? 'sm:max-w-4xl' : 'sm:max-w-xl'}
				onCloseAutoFocus={(event) => {
					if (trigger.current?.isConnected) {
						event.preventDefault();
						trigger.current.focus();
					}
				}}
			>
				<DialogTitle>{t('common.settings')}</DialogTitle>
				<Tabs
					value={tab}
					onValueChange={(next) => openTab(next as SettingsTab)}
					className="min-w-0"
				>
					<TabsList
						className="max-w-full flex-wrap h-auto justify-start"
						aria-label={t('common.settings')}
					>
						<TabsTrigger value="models">{t('model-parameters.settings')}</TabsTrigger>
						{advanced && (
							<TabsTrigger value="advanced">{t('settings.advanced')}</TabsTrigger>
						)}
						<TabsTrigger value="credentials">{t('settings.credentials')}</TabsTrigger>
						<TabsTrigger value="general">{t('settings.general')}</TabsTrigger>
					</TabsList>
					<TabsContent className="divide-y" value="models">
						{models}
						<div className="flex flex-wrap items-center justify-between gap-2 py-4">
							<span>{t('desk.defaultModel')}</span>
							<DeskModel
								allowClear
								value={defaults.model}
								onChange={(model) => defaults.update({ model })}
							/>
						</div>
						{!models && (
							<Link
								className="block pt-3 underline"
								to="/chat"
								state={{ settingsTab: 'models' }}
							>
								{t('settings.sessionSettings')}
							</Link>
						)}
					</TabsContent>
					{advanced && <TabsContent value="advanced">{advanced}</TabsContent>}
					<TabsContent
						className="h-[min(60dvh,34rem)] min-h-0 min-w-0 flex-none overflow-hidden rounded-lg border"
						value="credentials"
					>
						<CredentialPanel />
					</TabsContent>
					<TabsContent value="general" className="grid gap-3 pt-3">
						<dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-3">
							<dt>{t('setup.serverUrl')}</dt>
							<dd className="break-all">{getBaseUrl()}</dd>
							<dt>{t('setup.username')}</dt>
							<dd className="break-all">{getUserId()}</dd>
						</dl>
						<Button asChild variant="outline" className="justify-self-start">
							<Link to="/setup" onClick={() => setOpen(false)}>
								{t('settings.changeConnection')}
							</Link>
						</Button>
					</TabsContent>
				</Tabs>
			</DialogContent>
		</Dialog>
	);
}
