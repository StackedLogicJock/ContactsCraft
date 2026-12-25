import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Lock, Plus, X } from 'lucide-react';
import {
  areDefaultColumns,
  ColumnId,
  DEFAULT_VISIBLE_COLUMNS,
  TOGGLEABLE_COLUMNS,
} from '../tableColumns';

interface ColumnsChecklistProps {
  visibleColumns: ColumnId[];
  onToggleColumn: (col: ColumnId) => void;
  onResetColumns?: () => void;
  hasCustomWidths?: boolean;
  onResetWidths?: () => void;
  showHeader?: boolean;
  showLockedName?: boolean;
  compactHint?: boolean;
}

export const ColumnsChecklist: React.FC<ColumnsChecklistProps> = ({
  visibleColumns,
  onToggleColumn,
  onResetColumns,
  hasCustomWidths = false,
  onResetWidths,
  showHeader = true,
  showLockedName = false,
  compactHint = false,
}) => {
  const isDefault = areDefaultColumns(visibleColumns);

  return (
    <div>
      {showHeader && (
        <div className="flex items-center justify-between gap-2 mb-1.5">
          <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">
            Columns
          </span>
          {(onResetWidths || onResetColumns) && (
            <div className="flex items-center gap-2">
              {onResetWidths && (
                <button
                  type="button"
                  onClick={onResetWidths}
                  disabled={!hasCustomWidths}
                  className={`text-[11px] font-medium transition-colors ${
                    !hasCustomWidths
                      ? 'text-slate-300 dark:text-slate-600 cursor-default'
                      : 'text-blue-600 dark:text-blue-400 hover:underline'
                  }`}
                >
                  Reset widths
                </button>
              )}
              {onResetColumns && (
                <button
                  type="button"
                  onClick={onResetColumns}
                  disabled={isDefault}
                  className={`text-[11px] font-medium transition-colors ${
                    isDefault
                      ? 'text-slate-300 dark:text-slate-600 cursor-default'
                      : 'text-blue-600 dark:text-blue-400 hover:underline'
                  }`}
                >
                  Reset
                </button>
              )}
            </div>
          )}
        </div>
      )}
      {compactHint && (
        <p className="text-[11px] text-slate-500 dark:text-slate-400 leading-snug mb-2 px-1">
          Widen the list or close the inspector to view extra columns.
        </p>
      )}
      <div className="space-y-0.5 max-h-72 overflow-y-auto pr-0.5 custom-scrollbar">
        {showLockedName && (
          <div className="flex items-center justify-between gap-2 px-2 py-1 rounded-lg text-xs font-medium text-slate-400 dark:text-slate-500 select-none">
            <span className="flex items-center gap-2">
              <input
                type="checkbox"
                checked
                disabled
                readOnly
                aria-label="Name column (always visible)"
                className="rounded border-slate-300 dark:border-slate-700 text-blue-600 opacity-60 cursor-not-allowed"
              />
              <span>Name</span>
            </span>
            <Lock className="w-3 h-3 shrink-0" />
          </div>
        )}
        {TOGGLEABLE_COLUMNS.map((col) => {
          const checked = visibleColumns.includes(col.id);
          return (
            <label
              key={col.id}
              className="flex items-center gap-2 px-2 py-1 rounded-lg text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800/70 cursor-pointer select-none"
            >
              <input
                type="checkbox"
                checked={checked}
                onChange={() => onToggleColumn(col.id)}
                className="rounded border-slate-300 dark:border-slate-600 dark:bg-slate-900 text-blue-600 focus:ring-blue-500/30"
              />
              <span className="truncate">{col.label}</span>
            </label>
          );
        })}
      </div>
    </div>
  );
};

interface ColumnsPickerButtonProps {
  visibleColumns?: ColumnId[];
  compactMode?: boolean;
  variant?: 'header' | 'toolbar';
  onToggleColumn: (col: ColumnId) => void;
  onResetColumns?: () => void;
}

const POPOVER_WIDTH = 248;

export const ColumnsPickerButton: React.FC<ColumnsPickerButtonProps> = ({
  visibleColumns = DEFAULT_VISIBLE_COLUMNS,
  compactMode = false,
  variant = 'header',
  onToggleColumn,
  onResetColumns,
}) => {
  const [isOpen, setIsOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);
  const isDefault = areDefaultColumns(visibleColumns);

  useLayoutEffect(() => {
    if (!isOpen) {
      setPos(null);
      return;
    }
    const updatePosition = () => {
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const rawLeft = rect.right - POPOVER_WIDTH;
      const left = Math.max(8, Math.min(rawLeft, window.innerWidth - POPOVER_WIDTH - 8));
      const top = Math.max(8, Math.min(rect.bottom + 6, window.innerHeight - 360));
      setPos({ top, left });
    };
    updatePosition();
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', updatePosition, true);
    return () => {
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', updatePosition, true);
    };
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (popoverRef.current?.contains(target) || triggerRef.current?.contains(target)) return;
      setIsOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setIsOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', onMouseDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onMouseDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [isOpen]);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          setIsOpen((o) => !o);
        }}
        aria-label="Choose visible columns"
        aria-expanded={isOpen}
        aria-haspopup="dialog"
        title="Show or hide table columns"
        className={
          variant === 'toolbar'
            ? `inline-flex items-center justify-center gap-1.5 h-8 px-2.5 rounded-lg text-xs font-medium whitespace-nowrap border transition-colors shrink-0 ${
              !isDefault
                ? 'bg-blue-50/90 dark:bg-blue-500/15 border-blue-200/90 dark:border-blue-500/40 text-blue-700 dark:text-blue-300 hover:bg-blue-100/80 dark:hover:bg-blue-500/25'
                : isOpen
                  ? 'bg-slate-100 border-slate-300 text-slate-900 dark:bg-slate-800 dark:border-slate-600 dark:text-white'
                  : 'text-slate-700 bg-white border-slate-200/90 hover:bg-slate-50 hover:text-slate-900 hover:border-slate-300 dark:text-slate-200 dark:bg-[#111827] dark:border-slate-700/80 dark:hover:bg-slate-800 dark:hover:text-white dark:hover:border-slate-600'
            }`
            : `inline-flex items-center gap-1 h-5 px-1.5 rounded-md text-[10px] font-semibold normal-case tracking-normal whitespace-nowrap border transition-colors ${
              !isDefault
                ? 'bg-blue-50/90 dark:bg-blue-500/15 border-blue-200/90 dark:border-blue-500/40 text-blue-700 dark:text-blue-300 hover:bg-blue-100/80 dark:hover:bg-blue-500/25'
                : isOpen
                  ? 'bg-slate-200/70 dark:bg-slate-800 border-slate-300 dark:border-slate-600 text-slate-800 dark:text-slate-100'
                  : 'bg-white dark:bg-slate-900 border-slate-200/90 dark:border-slate-700/80 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 hover:text-slate-900 dark:hover:text-white'
            }`
        }
      >
        <Plus className={variant === 'toolbar' ? 'w-3.5 h-3.5 shrink-0' : 'w-2.5 h-2.5 shrink-0'} />
        <span className={variant === 'toolbar' ? 'hidden md:inline' : undefined}>Columns</span>
      </button>

      {isOpen && pos && createPortal(
        <div
          ref={popoverRef}
          role="dialog"
          aria-label="Visible columns"
          style={{ top: pos.top, left: pos.left, width: POPOVER_WIDTH }}
          onClick={(e) => e.stopPropagation()}
          className="fixed z-50 rounded-xl bg-white dark:bg-[#111827] border border-slate-200/90 dark:border-slate-700/80 shadow-lg dark:shadow-[0_12px_32px_-8px_rgba(0,0,0,0.65)] p-3 text-left normal-case tracking-normal font-normal text-slate-800 dark:text-slate-200"
        >
          <div className="flex items-center justify-between gap-2 pb-2 mb-2 border-b border-slate-100 dark:border-slate-800">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
              Columns
            </span>
            <div className="flex items-center gap-1.5">
              {onResetColumns && (
                <button
                  type="button"
                  onClick={onResetColumns}
                  disabled={isDefault}
                  className={`text-[11px] font-medium px-1 transition-colors ${
                    isDefault
                      ? 'text-slate-300 dark:text-slate-600 cursor-default'
                      : 'text-blue-600 dark:text-blue-400 hover:underline'
                  }`}
                >
                  Reset
                </button>
              )}
              <button
                type="button"
                onClick={() => setIsOpen(false)}
                aria-label="Close columns picker"
                className="p-0.5 rounded text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
          <ColumnsChecklist
            visibleColumns={visibleColumns}
            onToggleColumn={onToggleColumn}
            showHeader={false}
            showLockedName
            compactHint={compactMode}
          />
        </div>,
        document.body,
      )}
    </>
  );
};
