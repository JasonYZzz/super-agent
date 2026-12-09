import i18n from 'i18next';
import LanguageDetector from 'i18next-browser-languagedetector';
import { initReactI18next } from 'react-i18next';

import enTranslations from './locales/en.json';
import zhTranslations from './locales/zh.json';

i18n.use(LanguageDetector)
	.use(initReactI18next)
	.init({
		resources: {
			en: { translation: enTranslations },
			zh: { translation: zhTranslations },
		},
		fallbackLng: 'en',
		interpolation: {
			escapeValue: false,
		},
		detection: {
			order: ['localStorage', 'navigator'],
			caches: ['localStorage'],
		},
	});

/**
 * Keep `<html lang>` in step with the active language.
 *
 * Without this the attribute stayed at its initial "en" while the UI showed
 * Chinese, which broke two things at once: the `:lang(zh)` CJK typography
 * rules never matched, and assistive technology announced Chinese text with
 * an English voice. `i18next-browser-languagedetector` does not touch the
 * attribute, so this has to be wired by hand.
 */
function syncDocumentLang(language: string) {
	// Strip a region suffix so `zh-CN` still matches `:lang(zh)`.
	document.documentElement.lang = language.split('-')[0];
}

syncDocumentLang(i18n.language || 'en');
i18n.on('languageChanged', syncDocumentLang);

export default i18n;
