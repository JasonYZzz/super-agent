import { useContext } from 'react';

import type { ChatModelConfig } from '@/api';
import { LlmSelect } from '@/components/select/LlmSelect';
import { SettingsContext } from '@/context/SettingsContext';

export function DeskModel({
	value,
	onChange,
	allowClear = false,
}: {
	value: ChatModelConfig | null;
	allowClear?: boolean;
	onChange: (model: ChatModelConfig | null) => void;
}) {
	const { openTab } = useContext(SettingsContext);
	return (
		<LlmSelect
			allowClear={allowClear}
			value={value}
			onChange={onChange}
			onAddCredential={() => openTab('credentials')}
		/>
	);
}
