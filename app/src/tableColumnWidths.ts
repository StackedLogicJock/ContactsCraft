import { ColumnId } from './tableColumns';

export interface ColumnWidthSpec {
  defaultWidth: number;
  minWidth: number;
  maxWidth: number;
}

export type ColumnWidths = Partial<Record<ColumnId, number>>;

export const COLUMN_WIDTHS_STORAGE_KEY = 'contactscraft.columnWidths';
export const CHECKBOX_COLUMN_WIDTH = 36;
export const ACTIONS_COLUMN_WIDTH = 92;

export const COLUMN_WIDTH_SPECS: Record<ColumnId, ColumnWidthSpec> = {
  name: { defaultWidth: 230, minWidth: 180, maxWidth: 440 },
  company: { defaultWidth: 175, minWidth: 130, maxWidth: 380 },
  email: { defaultWidth: 220, minWidth: 170, maxWidth: 420 },
  phone: { defaultWidth: 165, minWidth: 145, maxWidth: 280 },
  groups: { defaultWidth: 185, minWidth: 140, maxWidth: 380 },
  city: { defaultWidth: 140, minWidth: 110, maxWidth: 280 },
  region: { defaultWidth: 140, minWidth: 115, maxWidth: 280 },
  country: { defaultWidth: 140, minWidth: 110, maxWidth: 280 },
  address: { defaultWidth: 220, minWidth: 165, maxWidth: 440 },
  title: { defaultWidth: 185, minWidth: 140, maxWidth: 380 },
  birthday: { defaultWidth: 125, minWidth: 105, maxWidth: 220 },
  notes: { defaultWidth: 230, minWidth: 165, maxWidth: 480 },
  updated: { defaultWidth: 125, minWidth: 105, maxWidth: 220 },
  sources: { defaultWidth: 190, minWidth: 165, maxWidth: 260 },
};

const VALID_IDS = new Set<string>(Object.keys(COLUMN_WIDTH_SPECS));

export const clampColumnWidth = (col: ColumnId, width: number): number => {
  const spec = COLUMN_WIDTH_SPECS[col];
  if (!Number.isFinite(width)) return spec.defaultWidth;
  return Math.round(Math.max(spec.minWidth, Math.min(spec.maxWidth, width)));
};

export const normalizeColumnWidths = (raw: unknown): ColumnWidths => {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
  const next: ColumnWidths = {};
  for (const [key, val] of Object.entries(raw as Record<string, unknown>)) {
    if (VALID_IDS.has(key) && typeof val === 'number' && Number.isFinite(val)) {
      next[key as ColumnId] = clampColumnWidth(key as ColumnId, val);
    }
  }
  return next;
};

export const loadColumnWidths = (): ColumnWidths => {
  try {
    const raw = localStorage.getItem(COLUMN_WIDTHS_STORAGE_KEY);
    if (!raw) return {};
    return normalizeColumnWidths(JSON.parse(raw));
  } catch {
    return {};
  }
};

export const saveColumnWidths = (widths: ColumnWidths): void => {
  try {
    const normalized = normalizeColumnWidths(widths);
    if (Object.keys(normalized).length === 0) {
      localStorage.removeItem(COLUMN_WIDTHS_STORAGE_KEY);
    } else {
      localStorage.setItem(COLUMN_WIDTHS_STORAGE_KEY, JSON.stringify(normalized));
    }
  } catch {
    // Ignore storage quota or private-mode errors
  }
};

export const hasCustomColumnWidths = (widths: ColumnWidths): boolean =>
  Object.keys(widths).length > 0;

/**
 * Computes rendered column pixel widths across active data columns.
 * - Custom-resized columns retain their saved width (clamped to [minWidth, maxWidth]).
 * - Unresized columns flex dynamically between `minWidth` and `defaultWidth`, or expand to fill
 *   available container width when extra horizontal space is present.
 * - When `containerWidth` is narrower than `chrome + sum(minWidths)`, each column holds at least
 *   its `minWidth` (or custom width) so the scroll container shows a horizontal scrollbar.
 */
export const computeRenderedColumnWidths = (
  columns: ColumnId[],
  customWidths: ColumnWidths,
  containerWidth: number,
  hasActionsCol: boolean,
): { widths: Record<string, number>; tableWidth: number } => {
  const chromeW = CHECKBOX_COLUMN_WIDTH + (hasActionsCol ? ACTIONS_COLUMN_WIDTH : 0);
  const minByCol: Record<string, number> = {};
  const prefByCol: Record<string, number> = {};
  let totalMin = 0;
  let totalPref = 0;

  for (const col of columns) {
    const spec = COLUMN_WIDTH_SPECS[col];
    const custom = customWidths[col];
    const minW = custom !== undefined ? clampColumnWidth(col, custom) : spec.minWidth;
    const prefW = custom !== undefined ? minW : spec.defaultWidth;
    minByCol[col] = minW;
    prefByCol[col] = prefW;
    totalMin += minW;
    totalPref += prefW;
  }

  const avail = containerWidth > 0 ? Math.max(0, Math.floor(containerWidth) - chromeW) : totalPref;
  const out: Record<string, number> = {};

  if (avail <= totalMin) {
    for (const col of columns) out[col] = minByCol[col];
    return { widths: out, tableWidth: chromeW + totalMin };
  }

  if (avail < totalPref) {
    const extra = avail - totalMin;
    const flexSpan = Math.max(1, totalPref - totalMin);
    let assigned = 0;
    columns.forEach((col, idx) => {
      if (idx === columns.length - 1) {
        out[col] = Math.max(minByCol[col], avail - assigned);
      } else {
        const share = Math.round(((prefByCol[col] - minByCol[col]) / flexSpan) * extra);
        const w = minByCol[col] + share;
        out[col] = w;
        assigned += w;
      }
    });
    return { widths: out, tableWidth: chromeW + avail };
  }

  const surplus = avail - totalPref;
  const flexCols = columns.filter((col) => customWidths[col] === undefined);
  const weightCols = flexCols.length > 0 ? flexCols : columns;
  const weightFor = (col: ColumnId) => (col === 'sources' ? 0.25 : 1);
  const totalWeight = weightCols.reduce((sum, col) => sum + weightFor(col), 0) || 1;
  const weightSet = new Set<ColumnId>(weightCols);

  let assigned = 0;
  let remainingSurplus = surplus;
  let remainingWeight = totalWeight;
  for (const col of columns) {
    let add = 0;
    if (weightSet.has(col)) {
      const w = weightFor(col);
      add = Math.round((remainingSurplus * w) / remainingWeight);
      remainingSurplus -= add;
      remainingWeight -= w;
    }
    const val = prefByCol[col] + add;
    out[col] = val;
    assigned += val;
  }

  return { widths: out, tableWidth: chromeW + assigned };
};
