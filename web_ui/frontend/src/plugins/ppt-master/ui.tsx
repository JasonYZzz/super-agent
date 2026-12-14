/**
 * The card's own controls: a button that keeps its width while it is busy,
 * collapsible sections that never reset what was typed, labelled fields, and
 * the frame every view shares. Ported from the PPT Master DSH plugin (MIT).
 */

import {
	useEffect,
	useRef,
	useState,
	type ButtonHTMLAttributes,
	type HTMLAttributes,
	type KeyboardEvent,
	type SyntheticEvent,
	type ReactNode,
	type RefObject,
} from 'react';

import { useRoving } from './focus';
import { useMaterialTier } from './material';
import type { CardDetail, Choice } from './types';

import './styles.css';

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
	primary?: boolean;
	pressed?: boolean;
	busy?: boolean;
	/** Rendered in the same cell as the idle words, so the button keeps its width while it works. */
	busyLabel?: string;
	small?: boolean;
	buttonRef?: RefObject<HTMLButtonElement | null>;
};

export function Button({
	primary,
	pressed,
	onClick,
	disabled,
	children,
	title,
	className,
	busy,
	busyLabel,
	small,
	buttonRef,
	...rest
}: ButtonProps) {
	const classes = ['ppt-master-btn'];
	if (primary) classes.push('ppt-master-btn-primary');
	if (small) classes.push('ppt-master-btn-small');
	if (className) classes.push(className);
	const inner = busyLabel ? (
		<span className="ppt-master-label">
			<span className={busy ? 'ppt-master-hidden' : undefined}>{children}</span>
			<span
				className={busy ? undefined : 'ppt-master-hidden'}
				aria-hidden={busy ? undefined : 'true'}
			>
				{busyLabel}
			</span>
		</span>
	) : (
		children
	);
	return (
		<button
			type="button"
			{...rest}
			ref={buttonRef}
			className={classes.join(' ')}
			aria-pressed={pressed === undefined ? undefined : pressed ? 'true' : 'false'}
			aria-busy={busy || undefined}
			onClick={onClick}
			disabled={disabled}
			title={title}
		>
			{inner}
		</button>
	);
}

type SectionProps = {
	title?: ReactNode;
	hint?: ReactNode;
	children?: ReactNode;
	collapsible?: boolean;
	summary?: ReactNode;
	defaultOpen?: boolean;
	detailsRef?: RefObject<HTMLDetailsElement | null>;
};

/**
 * One block of a card. A collapsible section is a native `<details>`: its
 * controls stay mounted, so folding never resets what was typed, and the
 * summary is focusable and expandable with the keyboard by itself.
 */
export function Section({
	title,
	hint,
	children,
	collapsible,
	summary,
	defaultOpen = false,
	detailsRef,
}: SectionProps) {
	if (!collapsible) {
		return (
			<section className="ppt-master-sec">
				{title ? <h3 className="ppt-master-sec-title">{title}</h3> : null}
				{hint ? <p className="ppt-master-hint">{hint}</p> : null}
				{children}
			</section>
		);
	}
	return (
		<details className="ppt-master-details" open={defaultOpen} ref={detailsRef}>
			<summary className="ppt-master-summary">
				<span className="ppt-master-summary-text">{summary || title}</span>
				{hint ? <span className="ppt-master-hint">{hint}</span> : null}
			</summary>
			<div className="ppt-master-details-body">{children}</div>
		</details>
	);
}

type TextFieldProps = {
	label: ReactNode;
	value: string | undefined;
	onChange?: (value: string) => void;
	placeholder?: string;
	rows?: number;
	locked?: boolean;
	hint?: ReactNode;
	inputId: string;
	disabled?: boolean;
	error?: ReactNode;
	onFocus?: () => void;
	inputRef?: RefObject<HTMLInputElement | HTMLTextAreaElement | null>;
	name?: string;
};

export function TextField({
	label,
	value,
	onChange,
	placeholder,
	rows,
	locked,
	hint,
	inputId,
	disabled,
	error,
	onFocus,
	inputRef,
	name,
}: TextFieldProps) {
	const area = Boolean(rows);
	const classes = ['ppt-master-input'];
	if (area) classes.push('ppt-master-ta');
	if (error) classes.push('ppt-master-input-error');
	const control = area ? (
		<textarea
			id={inputId}
			name={name}
			className={classes.join(' ')}
			rows={rows}
			value={value ?? ''}
			placeholder={placeholder}
			disabled={disabled || locked}
			aria-invalid={error ? 'true' : undefined}
			aria-describedby={error ? `${inputId}-error` : undefined}
			ref={inputRef as RefObject<HTMLTextAreaElement | null>}
			onFocus={onFocus}
			onChange={(event) => onChange?.(event.target.value)}
		/>
	) : (
		<input
			id={inputId}
			name={name}
			className={classes.join(' ')}
			value={value ?? ''}
			placeholder={placeholder}
			disabled={disabled || locked}
			aria-invalid={error ? 'true' : undefined}
			aria-describedby={error ? `${inputId}-error` : undefined}
			ref={inputRef as RefObject<HTMLInputElement | null>}
			onFocus={onFocus}
			onChange={(event) => onChange?.(event.target.value)}
		/>
	);
	return (
		<div className="ppt-master-field">
			<label className="ppt-master-field-label" htmlFor={inputId}>
				{label}
			</label>
			<div>
				{control}
				{error ? (
					<p className="ppt-master-field-error" id={`${inputId}-error`} role="alert">
						{error}
					</p>
				) : null}
				{hint ? <p className="ppt-master-hint">{hint}</p> : null}
			</div>
		</div>
	);
}

type ChoicesProps<T extends string | string[]> = {
	options?: Choice[];
	value: T;
	onChange?: (value: T) => void;
	multiple?: boolean;
	disabled?: boolean;
	stacked?: boolean;
	cards?: boolean;
	label?: string;
};

/**
 * Single- or multi-select options.
 *
 * A single choice is a radiogroup: one tab stop, arrow keys move the choice,
 * and the reader hears "selected" on the checked option. A multiple choice
 * keeps independent pressed buttons, one tab stop each, so every option's
 * state is announced on its own. `stacked` renders full-width rows for
 * options whose description matters; `cards` renders them as cards with a
 * check mark on the chosen one.
 */
export function Choices<T extends string | string[]>({
	options,
	value,
	onChange,
	multiple,
	disabled,
	stacked,
	cards,
	label,
}: ChoicesProps<T>) {
	const list = options || [];
	const selected = multiple ? (value as string[]) || [] : ([value] as string[]);
	const refs = useRef<(HTMLElement | null)[]>([]);
	const current = list.findIndex((option) => selected.includes(option.id));

	const toggle = (id: string) => {
		if (multiple) {
			const next = selected.includes(id)
				? selected.filter((item) => item !== id)
				: [...selected, id];
			onChange?.(next as T);
			return;
		}
		onChange?.(id as T);
	};
	const onKey = useRoving(
		list.length,
		Math.max(0, current),
		(index) => onChange?.(list[index].id as T),
		refs,
	);

	const items = list.map((option, index) => {
		const checked = selected.includes(option.id);
		const classes: string[] = [];
		if (cards) classes.push('ppt-master-card', 'ppt-master-radio-card');
		else classes.push(stacked ? 'ppt-master-option' : 'ppt-master-chip');
		return (
			<button
				key={option.id}
				ref={(node) => {
					refs.current[index] = node;
				}}
				type="button"
				role={multiple ? undefined : 'radio'}
				aria-checked={multiple ? undefined : checked ? 'true' : 'false'}
				aria-pressed={multiple ? (checked ? 'true' : 'false') : undefined}
				tabIndex={multiple || checked ? 0 : -1}
				disabled={disabled}
				className={classes.join(' ')}
				title={option.desc || undefined}
				data-ppt-master-option={option.id}
				onClick={() => toggle(option.id)}
			>
				{cards ? <Check /> : null}
				<span className={cards ? 'ppt-master-card-name' : 'ppt-master-option-label'}>
					{option.label}
				</span>
				{option.desc ? (
					<small className={cards ? 'ppt-master-card-note' : undefined}>
						{option.desc}
					</small>
				) : null}
			</button>
		);
	});
	const props = { 'aria-label': label, onKeyDown: multiple ? undefined : onKey };
	if (cards)
		return (
			<div className="ppt-master-grid" role="radiogroup" {...props}>
				{items}
			</div>
		);
	return stacked ? (
		<div className="ppt-master-options" role={multiple ? 'group' : 'radiogroup'} {...props}>
			{items}
		</div>
	) : (
		<div className="ppt-master-row" role={multiple ? 'group' : 'radiogroup'} {...props}>
			{items}
		</div>
	);
}

type ToggleProps = {
	label: ReactNode;
	desc?: ReactNode;
	checked?: boolean;
	onChange?: (checked: boolean) => void;
	disabled?: boolean;
	id: string;
};

export function Toggle({ label, desc, checked, onChange, disabled, id }: ToggleProps) {
	return (
		<label className="ppt-master-toggle" htmlFor={id}>
			<input
				id={id}
				type="checkbox"
				checked={Boolean(checked)}
				disabled={disabled}
				onChange={(event) => onChange?.(event.target.checked)}
			/>
			<div>
				<span>{label}</span>
				{desc ? <small>{desc}</small> : null}
			</div>
		</label>
	);
}

export function Swatches({ palette }: { palette?: Record<string, string> }) {
	const entries = Object.entries(palette || {}).filter(
		([, hex]) => typeof hex === 'string' && hex,
	);
	return (
		<div className="ppt-master-swatches" aria-hidden="true">
			{entries.map(([role, hex]) => (
				<span
					key={role}
					className="ppt-master-swatch"
					style={{ backgroundColor: hex }}
					title={`${role} ${hex}`}
				/>
			))}
		</div>
	);
}

/** A check mark drawn outside the image it vouches for; read out as text. */
export function Check({ className }: { className?: string }) {
	return (
		<span className={`ppt-master-check${className ? ` ${className}` : ''}`} aria-hidden="true">
			<svg viewBox="0 0 16 16" width="12" height="12" focusable="false">
				<path
					d="M3 8.5l3.2 3.2L13 5"
					fill="none"
					stroke="currentColor"
					strokeWidth="2.2"
					strokeLinecap="round"
					strokeLinejoin="round"
				/>
			</svg>
		</span>
	);
}

type NoticeProps = {
	tone?: 'warn' | 'error' | 'status';
	children?: ReactNode;
	focusRef?: RefObject<HTMLDivElement | null>;
	title?: ReactNode;
} & Omit<HTMLAttributes<HTMLDivElement>, 'title' | 'children'>;

/** A message from the card. Errors are alerts; `focusable` ones can receive focus so a keyboard user lands on the reason. */
export function Notice({ tone, children, focusRef, title, ...rest }: NoticeProps) {
	const classes = ['ppt-master-note'];
	if (tone === 'warn') classes.push('ppt-master-note-warn');
	if (tone === 'error') classes.push('ppt-master-note-error');
	if (tone === 'status') classes.push('ppt-master-note-status');
	return (
		<div
			{...rest}
			className={classes.join(' ')}
			role={tone === 'error' ? 'alert' : tone === 'status' ? 'status' : undefined}
			tabIndex={focusRef ? -1 : undefined}
			ref={focusRef}
		>
			{title && tone === 'error' ? (
				<strong className="ppt-master-note-title">{title}</strong>
			) : null}
			{children}
		</div>
	);
}

type Bar = {
	status?: ReactNode;
	statusId?: string;
	label?: string;
	actions: ReactNode;
};

/** Whether content is passing under the card's bottom bar and its sticky top bar. */
const scrollEdgesOf = Object.assign(
	(node: HTMLDivElement): { under: boolean; top: boolean } => ({
		under: node.scrollTop + node.clientHeight < node.scrollHeight - 1,
		top: node.scrollTop > 1,
	}),
	{ EMPTY: { under: false, top: false } },
);

type CardShellProps = {
	detail: CardDetail;
	view: 'confirm' | 'preview';
	kicker?: ReactNode;
	title: ReactNode;
	meta?: ReactNode;
	headerExtra?: ReactNode;
	error?: ReactNode;
	children?: ReactNode;
	bar?: Bar | null;
	cardRef?: RefObject<HTMLDivElement | null>;
	onKeyDown?: (event: KeyboardEvent<HTMLDivElement>) => void;
};

/**
 * The card frame every view shares: the host's content surface, the title
 * that names the task, the body, and one floating action bar at the bottom
 * that stays reachable while the body scrolls under it.
 */
export function CardShell({
	detail,
	view,
	kicker,
	title,
	meta,
	headerExtra,
	error,
	children,
	bar,
	cardRef,
	onKeyDown,
}: CardShellProps) {
	const tier = useMaterialTier();
	const fallbackRef = useRef<HTMLDivElement>(null);
	const root = cardRef || fallbackRef;
	const errorRef = useRef<HTMLDivElement>(null);
	const [edges, setEdges] = useState(scrollEdgesOf.EMPTY);

	// The bars show their edge only while content is actually passing under them.
	const onScroll = (event: SyntheticEvent<HTMLDivElement>) =>
		setEdges(scrollEdgesOf(event.currentTarget));
	useEffect(() => {
		const node = root.current;
		if (!node) return undefined;
		setEdges(scrollEdgesOf(node));
		if (typeof ResizeObserver === 'undefined') return undefined;
		const observer = new ResizeObserver(() => setEdges(scrollEdgesOf(node)));
		observer.observe(node);
		return () => observer.disconnect();
	}, [root, children]);

	// Where focus lands when the card opens: a restored draft, or the reason
	// the previous round could not finish.
	useEffect(() => {
		if (!detail.focus) return;
		const frame = requestAnimationFrame(() => {
			if (detail.focus === 'error') {
				const target = errorRef.current;
				const first =
					target?.querySelector('[data-ppt-master-focus]') || target?.firstElementChild;
				(first as HTMLElement | null)?.focus();
				return;
			}
			root.current?.querySelector<HTMLElement>('[data-ppt-master-focus]')?.focus();
		});
		return () => cancelAnimationFrame(frame);
	}, [detail.focus, root]);

	return (
		<div
			className="ppt-master"
			lang={detail.lang}
			data-ppt-master-view={view}
			data-ppt-master-stage={detail.stage}
			data-ppt-master-material={tier}
			data-ppt-master-top-under={edges.top ? '1' : '0'}
			data-ppt-master-nonce={detail.nonce}
			ref={root}
			onKeyDown={onKeyDown}
			onScroll={onScroll}
		>
			<header className="ppt-master-h">
				<div className="ppt-master-h-text">
					{kicker ? <p className="ppt-master-kicker">{kicker}</p> : null}
					<h2 tabIndex={-1}>{title}</h2>
					{meta ? <p className="ppt-master-meta">{meta}</p> : null}
				</div>
				{headerExtra ? <div className="ppt-master-row">{headerExtra}</div> : null}
			</header>

			{children}

			{/* The footer sticks to the bottom: a reason for a failure and the
			    actions stay together on screen, however long the body is. */}
			{bar || error ? (
				<div className="ppt-master-footer" data-under={edges.under ? '1' : '0'}>
					{error ? (
						<div ref={errorRef} className="ppt-master-footer-error">
							{error}
						</div>
					) : null}
					{bar ? (
						<div className="ppt-master-bar" role="group" aria-label={bar.label}>
							{bar.status ? (
								<span className="ppt-master-bar-status" id={bar.statusId}>
									{bar.status}
								</span>
							) : (
								<span className="ppt-master-spacer" />
							)}
							<div className="ppt-master-row ppt-master-bar-actions">
								{bar.actions}
							</div>
						</div>
					) : null}
				</div>
			) : null}
		</div>
	);
}
