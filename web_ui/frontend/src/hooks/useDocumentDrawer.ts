import { createContext, useContext } from 'react';

export const DocumentDrawerContext = createContext<{
	active: string | null;
	select: (id: string | null) => void;
	wide: boolean;
	visibleOutput: string | null;
	setVisibleOutput: React.Dispatch<React.SetStateAction<string | null>>;
} | null>(null);

export function useDocumentDrawer() {
	return useContext(DocumentDrawerContext);
}
