import {
  CanonicalContact, ContactGroup, CreateGroupRequest, SmartFilter, UpdateGroupRequest,
} from './types';
import { DEMO_GROUPS } from './demoData';

const GROUPS_KEY = 'contactscraft_demo_groups';
const FILTERS_KEY = 'contactscraft_demo_smart_filters';

const loadList = <T,>(key: string, fallback: T[]): T[] => {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return structuredClone(fallback);
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as T[]) : structuredClone(fallback);
  } catch {
    return structuredClone(fallback);
  }
};

const saveList = <T,>(key: string, items: T[]) => {
  try { localStorage.setItem(key, JSON.stringify(items)); } catch { /* ignore storage quota */ }
};

let demoGroups: ContactGroup[] = loadList<ContactGroup>(GROUPS_KEY, DEMO_GROUPS);
let demoSmartFilters: SmartFilter[] = loadList<SmartFilter>(FILTERS_KEY, []);

type ContactsUpdater = (fn: (contacts: CanonicalContact[]) => CanonicalContact[]) => void;
type ActivityLogger = (action: string, detail: string, count?: number) => void;

export const demoCollections = {
  getGroups: (): ContactGroup[] => structuredClone(demoGroups),

  createGroup: (
    payload: CreateGroupRequest,
    updateContacts: ContactsUpdater,
    logActivity: ActivityLogger,
  ): ContactGroup => {
    const name = payload.name.trim();
    if (!name) throw new Error('Group name is required');
    const memberIds = Array.from(new Set(payload.member_ids ?? []));
    const created: ContactGroup = {
      id: crypto.randomUUID(),
      name,
      provider: payload.provider ?? 'local',
      members: memberIds,
    };
    demoGroups = [...demoGroups, created];
    saveList(GROUPS_KEY, demoGroups);
    if (memberIds.length > 0) {
      const idSet = new Set(memberIds);
      updateContacts((list) => list.map((c) => (
        idSet.has(c.id) && !c.groups.includes(created.id)
          ? { ...c, groups: [...c.groups, created.id] }
          : c
      )));
    }
    logActivity('group', `Created group "${name}"`, memberIds.length);
    return structuredClone(created);
  },

  updateGroup: (
    groupId: string,
    payload: UpdateGroupRequest,
    updateContacts: ContactsUpdater,
    logActivity: ActivityLogger,
  ): ContactGroup => {
    const existing = demoGroups.find((g) => g.id === groupId);
    if (!existing) throw new Error('Group not found');
    const nextName = payload.name !== undefined ? payload.name.trim() : existing.name;
    if (!nextName) throw new Error('Group name cannot be empty');
    const nextMembers = payload.member_ids !== undefined
      ? Array.from(new Set(payload.member_ids))
      : existing.members;
    const updated: ContactGroup = {
      ...existing,
      name: nextName,
      provider: payload.provider ?? existing.provider ?? 'local',
      members: nextMembers,
    };
    demoGroups = demoGroups.map((g) => (g.id === groupId ? updated : g));
    saveList(GROUPS_KEY, demoGroups);
    if (payload.member_ids !== undefined) {
      const idSet = new Set(nextMembers);
      updateContacts((list) => list.map((c) => {
        const has = c.groups.includes(groupId);
        if (idSet.has(c.id) && !has) return { ...c, groups: [...c.groups, groupId] };
        if (!idSet.has(c.id) && has) return { ...c, groups: c.groups.filter((id) => id !== groupId) };
        return c;
      }));
    }
    logActivity('group', `Updated group "${nextName}"`, nextMembers.length);
    return structuredClone(updated);
  },

  deleteGroup: (
    groupId: string,
    updateContacts: ContactsUpdater,
    logActivity: ActivityLogger,
  ): { status: string; id: string } => {
    const removed = demoGroups.find((g) => g.id === groupId);
    demoGroups = demoGroups.filter((g) => g.id !== groupId);
    saveList(GROUPS_KEY, demoGroups);
    updateContacts((list) => list.map((c) => (
      c.groups.includes(groupId) ? { ...c, groups: c.groups.filter((id) => id !== groupId) } : c
    )));
    if (removed) logActivity('group', `Deleted group "${removed.name}"`, 1);
    return { status: 'deleted', id: groupId };
  },

  addMembersToGroup: (groupId: string, contactIds: string[]) => {
    let changed = false;
    demoGroups = demoGroups.map((g) => {
      if (g.id !== groupId) return g;
      const merged = Array.from(new Set([...g.members, ...contactIds]));
      if (merged.length !== g.members.length) changed = true;
      return { ...g, members: merged };
    });
    if (changed) saveList(GROUPS_KEY, demoGroups);
  },

  getSmartFilters: (): SmartFilter[] => structuredClone(demoSmartFilters),

  createSmartFilter: (payload: SmartFilter, logActivity: ActivityLogger): SmartFilter => {
    const name = payload.name.trim();
    if (!name) throw new Error('Smart filter name is required');
    const id = payload.id?.trim() || crypto.randomUUID();
    const saved: SmartFilter = { ...structuredClone(payload), id, name };
    const exists = demoSmartFilters.some((f) => f.id === id);
    demoSmartFilters = exists
      ? demoSmartFilters.map((f) => (f.id === id ? saved : f))
      : [...demoSmartFilters, saved];
    saveList(FILTERS_KEY, demoSmartFilters);
    logActivity('filter', `${exists ? 'Updated' : 'Created'} smart filter "${name}"`, saved.rules.length);
    return structuredClone(saved);
  },

  deleteSmartFilter: (filterId: string, logActivity: ActivityLogger): { status: string; id: string } => {
    const removed = demoSmartFilters.find((f) => f.id === filterId);
    demoSmartFilters = demoSmartFilters.filter((f) => f.id !== filterId);
    saveList(FILTERS_KEY, demoSmartFilters);
    if (removed) logActivity('filter', `Deleted smart filter "${removed.name}"`, 1);
    return { status: 'deleted', id: filterId };
  },
};
