export type Params = Record<string, number | boolean>;

/**
 * One entry of a set.
 * - kind 'parametric': has params, can be edited (editor bricks, parts with a parametric
 *   definition from their name, image-based reconstructions).
 * - kind 'stl': a stored mesh (LDraw model) referenced by part id; read-only.
 * quantity: how many to print (used later when laying out print plates).
 */
export interface SetItem {
  id: string;
  name: string;
  kind: 'parametric' | 'stl';
  origin: 'editor' | 'name' | 'image' | 'ldraw';
  quantity: number;
  params?: Params;
  partId?: string;
  color?: string;
}
