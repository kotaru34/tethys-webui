/** Chat-local option IDs. Never copy user-global picks or provider params. */
export type ModelControlPicks = Record<string, Record<string, string>>;

const record = (value: unknown): Record<string, unknown> =>
	value && typeof value === 'object' && !Array.isArray(value)
		? (value as Record<string, unknown>)
		: {};
const own = (value: object, key: string) => Object.prototype.hasOwnProperty.call(value, key);

/** Keep only explicit picks which still exist in the model's current option catalog.
 * Missing choices deliberately stay missing: the backend resolves the current model default.
 */
export function approvedModelControlPicks(raw: unknown, models: readonly any[]): ModelControlPicks {
	const saved = record(raw);
	const result: [string, Record<string, string>][] = [];
	for (const model of models) {
		if (!model || typeof model.id !== 'string' || !own(saved, model.id)) continue;
		const controls = record(model.info?.params?.model_controls);
		const choices: [string, string][] = [];
		for (const [key, choice] of Object.entries(record(saved[model.id]))) {
			if (!own(controls, key) || typeof choice !== 'string') continue;
			const options = record(record(controls[key]).options);
			if (own(options, choice)) choices.push([key, choice]);
		}
		if (choices.length) result.push([model.id, Object.fromEntries(choices)]);
	}
	return Object.fromEntries(result);
}

/** Update one chat/model/control, leaving other model choices intact.
 * An empty value is "Default" and removes the explicit override.
 */
export function changeModelControlPick(
	raw: unknown, modelId: string, key: string, value: string
): ModelControlPicks {
	const saved = Object.fromEntries(
		Object.entries(record(raw)).map(([id, choices]) => [
			id, Object.fromEntries(Object.entries(record(choices)).filter(
				(entry): entry is [string, string] => typeof entry[1] === 'string'
			))
		])
	) as ModelControlPicks;
	const choices = own(saved, modelId) ? saved[modelId] : {};
	const next = Object.fromEntries(Object.entries(choices).filter(([id]) => id !== key));
	if (value) Object.defineProperty(next, key, {
		value, enumerable: true, configurable: true, writable: true
	});
	delete saved[modelId];
	if (Object.keys(next).length) Object.defineProperty(saved, modelId, {
		value: next, enumerable: true, configurable: true, writable: true
	});
	return saved;
}
