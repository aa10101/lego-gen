/**
 * Multi-selection helpers for the set list and the bag parts table.
 *
 * A selection is an array of ids in the ORDER OF SELECTION: selection[0] is the primary
 * item (the one shown in the viewer, highlighted blue, and the source of displayed values
 * when the selected items differ).
 */

/** Plain click selects only the item; Ctrl/Cmd+click adds it (or removes it if selected). */
export function clickSelect<T>(selection: T[], id: T, additive: boolean): T[] {
  if (!additive) return [id];
  return selection.includes(id) ? selection.filter((s) => s !== id) : [...selection, id];
}

export interface FieldState<V> {
  /** value shown in the control: the primary (first selected) item's value */
  value: V | undefined;
  /** true when the selected items do not all have the same value -> blue background */
  mixed: boolean;
  /** how many selected items the field applies to */
  count: number;
}

/**
 * State of one field across the selected items, given in selection order.
 * `get` returns undefined for items the field does not apply to (e.g. read-only meshes).
 */
export function fieldState<I, V>(selected: I[], get: (item: I) => V | undefined): FieldState<V> {
  const values = selected.map(get).filter((v): v is V => v !== undefined);
  if (!values.length) return { value: undefined, mixed: false, count: 0 };
  const first = values[0];
  return { value: first, mixed: values.some((v) => v !== first), count: values.length };
}
