import { createContext } from 'react';

export type SettingsTab = 'general' | 'models' | 'advanced' | 'credentials';
export const SettingsContext = createContext<{
	open: boolean;
	tab: SettingsTab;
	openTab: (tab: SettingsTab) => void;
	setOpen: (open: boolean) => void;
	trigger: { current: HTMLElement | null };
}>({
	tab: 'general',
	openTab: () => {},
	open: false,
	setOpen: () => {},
	trigger: { current: null },
});
