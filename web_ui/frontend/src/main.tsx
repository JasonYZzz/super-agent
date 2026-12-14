import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';

import './index.css';
import './i18n';
import App from './App.tsx';
import { TooltipProvider } from '@/components/ui/tooltip.tsx';

const DENSITY_KEY = 'ui_density';
const DENSITIES = ['comfortable', 'compact'] as const;
type Density = (typeof DENSITIES)[number];

/**
 * Density is a document-level attribute, not React state: the CSS reads it
 * through `--density-*` custom properties, so it has to be on the root
 * before first paint or a long run flashes at the wrong spacing.
 *
 * Opt in with `?density=compact` (which also persists it) or by setting
 * `localStorage.ui_density`. There is no settings surface for it yet, so
 * this stays a URL/localStorage affordance rather than a hidden toggle.
 */
function applyDensity(): Density {
	let density: Density = 'comfortable';
	try {
		const requested = new URLSearchParams(window.location.search).get('density');
		const stored = localStorage.getItem(DENSITY_KEY);
		const candidate = requested ?? stored;
		if (candidate && (DENSITIES as readonly string[]).includes(candidate)) {
			density = candidate as Density;
			// Only a URL request persists — a stale localStorage value
			// should not silently override an explicit choice forever.
			if (requested) localStorage.setItem(DENSITY_KEY, density);
		}
	} catch {
		// Private mode or blocked storage: comfortable is a safe default.
	}
	document.documentElement.dataset.density = density;
	return density;
}

applyDensity();

// Browsers match :focus-visible on text fields even after a mouse click.
// Track Tab navigation separately so typing after a click doesn't restore the outline.
document.addEventListener(
	'pointerdown',
	() => document.documentElement.removeAttribute('data-tab-focus'),
	true,
);
document.addEventListener(
	'keydown',
	(event) => {
		if (event.key === 'Tab') document.documentElement.setAttribute('data-tab-focus', '');
	},
	true,
);

createRoot(document.getElementById('root')!).render(
	<StrictMode>
		<TooltipProvider>
			<App />
		</TooltipProvider>
	</StrictMode>,
);
