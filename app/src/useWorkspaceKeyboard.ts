import React, { useEffect, useState } from 'react';
import { CanonicalContact } from './types';

export const LIST_WIDTH_KEY = 'contactscraft.listWidth';
export const DEFAULT_LIST_WIDTH = 380;
const clampListWidth = (w: number) => Math.min(960, Math.max(280, Math.round(w)));

const loadNumber = (key: string, fallback: number): number => {
  try {
    const raw = localStorage.getItem(key);
    const parsed = raw ? Number(JSON.parse(raw)) : NaN;
    return Number.isFinite(parsed) ? clampListWidth(parsed) : fallback;
  } catch {
    return fallback;
  }
};

const isEditableTarget = (el: EventTarget | null): boolean => {
  if (!(el instanceof HTMLElement)) return false;
  return el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable;
};

export function useResizableListWidth() {
  const [listWidth, setListWidth] = useState<number>(() => loadNumber(LIST_WIDTH_KEY, DEFAULT_LIST_WIDTH));
  const [resizing, setResizing] = useState(false);
  const [isDesktop, setIsDesktop] = useState(() => typeof window === 'undefined' || window.innerWidth >= 1024);

  useEffect(() => {
    localStorage.setItem(LIST_WIDTH_KEY, String(listWidth));
  }, [listWidth]);

  useEffect(() => {
    const mq = window.matchMedia('(min-width: 1024px)');
    const onChange = () => setIsDesktop(mq.matches);
    onChange();
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  const startResize = (e: React.MouseEvent) => {
    e.preventDefault();
    const startX = e.clientX;
    const startW = listWidth;
    setResizing(true);
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
    const onMove = (ev: MouseEvent) => setListWidth(clampListWidth(startW + ev.clientX - startX));
    const onUp = () => {
      setResizing(false);
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  };

  const resetWidth = () => setListWidth(DEFAULT_LIST_WIDTH);

  return { listWidth, resizing, isDesktop, startResize, resetWidth };
}

interface WorkspaceShortcutOptions {
  modalOpen: boolean;
  canStepList: boolean;
  contacts: CanonicalContact[];
  selectedId: string | null;
  searchInputRef: React.RefObject<HTMLInputElement | null>;
  onTogglePalette: () => void;
  onSelectContact: (contact: CanonicalContact) => void;
  onNewContact?: () => void;
  onSyncNow?: () => void;
}

export function useWorkspaceShortcuts({
  modalOpen,
  canStepList,
  contacts,
  selectedId,
  searchInputRef,
  onTogglePalette,
  onSelectContact,
  onNewContact,
  onSyncNow,
}: WorkspaceShortcutOptions) {
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        onTogglePalette();
        return;
      }
      if (isEditableTarget(e.target) || modalOpen) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;

      const key = e.key.toLowerCase();

      if (e.key === '/') {
        e.preventDefault();
        searchInputRef.current?.focus();
        searchInputRef.current?.select();
        return;
      }

      if (key === 'n' && onNewContact) {
        e.preventDefault();
        onNewContact();
        return;
      }

      if (key === 's' && onSyncNow) {
        e.preventDefault();
        onSyncNow();
        return;
      }

      const isNext = e.key === 'ArrowDown' || key === 'j';
      const isPrev = e.key === 'ArrowUp' || key === 'k';

      if ((isNext || isPrev) && canStepList && contacts.length > 0) {
        e.preventDefault();
        const cur = selectedId ? contacts.findIndex((c) => c.id === selectedId) : -1;
        const nextIdx = isNext
          ? (cur < 0 ? 0 : Math.min(contacts.length - 1, cur + 1))
          : (cur < 0 ? contacts.length - 1 : Math.max(0, cur - 1));
        onSelectContact(contacts[nextIdx]);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [canStepList, contacts, modalOpen, onNewContact, onSelectContact, onSyncNow, onTogglePalette, searchInputRef, selectedId]);
}
