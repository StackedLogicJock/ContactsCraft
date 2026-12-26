import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Ban, CheckCircle2, GitMerge, Loader2, RefreshCw, Sparkles, Trash2, Wand2, X,
} from 'lucide-react';
import {
  applyHygieneFix, deleteContact, getDuplicates, getHygieneFixes, ignoreDuplicate,
  mergeContacts, mergeExactDuplicates, updateContact,
} from '../api';
import { CanonicalContact, DuplicateCluster, HygieneIssue, ProviderLink } from '../types';
import { ContactAvatar } from './ContactAvatar';
import { ProviderBadges } from './InspectorHelpers';

interface DedupeModalProps {
  open: boolean;
  initialTab?: ModalTab;
  contacts: CanonicalContact[];
  manualContactIds?: string[] | null;
  onClose: () => void;
  onMerged: () => void;
}

interface ClusterSelection {
  primaryId: string;
  nameSourceId?: string;
  companySourceId?: string;
  titleSourceId?: string;
}

export type DedupeModalTab = 'duplicates' | 'fixes';
type ModalTab = DedupeModalTab;

function buildUnionMergedContact(
  members: CanonicalContact[],
  selection?: ClusterSelection,
): CanonicalContact {
  const ordered = selection?.primaryId
    ? [
        ...members.filter((m) => m.id === selection.primaryId),
        ...members.filter((m) => m.id !== selection.primaryId),
      ]
    : members;
  const [primary, ...rest] = ordered;
  const byId = new Map(ordered.map((m) => [m.id, m]));

  const nameSource = (selection?.nameSourceId && byId.get(selection.nameSourceId)) || primary;
  const companySource = (selection?.companySourceId && byId.get(selection.companySourceId)) || primary;
  const titleSource = (selection?.titleSourceId && byId.get(selection.titleSourceId)) || primary;

  const emails = [...primary.emails];
  const phones = [...primary.phones];
  const addresses = [...primary.addresses];
  const groups = new Set<string>(primary.groups ?? []);
  const notes = new Set<string>(primary.notes?.trim() ? [primary.notes.trim()] : []);
  const sourceAccounts: Record<string, string> = { ...(primary.source_accounts ?? {}) };
  const links: Record<string, ProviderLink> = { ...(primary.links ?? {}) };
  let company = companySource.company;
  let title = titleSource.title;
  let pinned = Boolean(primary.pinned);

  for (const m of rest) {
    m.emails.forEach((e) => {
      if (!emails.some((x) => x.email.toLowerCase() === e.email.toLowerCase())) emails.push(e);
    });
    m.phones.forEach((p) => {
      const d = p.number.replace(/\D/g, '');
      const k = d.length >= 10 ? d.slice(-10) : d;
      if (!phones.some((x) => {
        const xd = x.number.replace(/\D/g, '');
        return (xd.length >= 10 ? xd.slice(-10) : xd) === k;
      })) {
        phones.push(p);
      }
    });
    m.addresses.forEach((a) => {
      const key = (a.formatted || `${a.street ?? ''}|${a.city ?? ''}`).toLowerCase().trim();
      if (key && !addresses.some((x) => (x.formatted || `${x.street ?? ''}|${x.city ?? ''}`).toLowerCase().trim() === key)) {
        addresses.push(a);
      }
    });
    (m.groups ?? []).forEach((g) => groups.add(g));
    if (m.notes?.trim()) notes.add(m.notes.trim());
    Object.assign(sourceAccounts, m.source_accounts ?? {});
    Object.assign(links, m.links ?? {});
    if (!company && m.company) company = m.company;
    if (!title && m.title) title = m.title;
    if (m.pinned) pinned = true;
  }

  return {
    ...primary,
    first_name: nameSource.first_name || primary.first_name,
    last_name: nameSource.last_name,
    company,
    title,
    emails,
    phones,
    addresses,
    groups: Array.from(groups),
    notes: Array.from(notes).join('\n---\n') || null,
    source_accounts: sourceAccounts,
    links,
    pinned,
  };
}

export const DedupeModal: React.FC<DedupeModalProps> = ({
  open,
  initialTab = 'duplicates',
  contacts,
  manualContactIds,
  onClose,
  onMerged,
}) => {
  const [tab, setTab] = useState<ModalTab>(initialTab);
  const [clusters, setClusters] = useState<DuplicateCluster[]>([]);
  const [fixes, setFixes] = useState<HygieneIssue[]>([]);
  const [selections, setSelections] = useState<Record<string, ClusterSelection>>({});
  const [loading, setLoading] = useState(false);
  const [busyIds, setBusyIds] = useState<Set<string>>(() => new Set());
  const [batchMessage, setBatchMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const isManual = Boolean(manualContactIds && manualContactIds.length >= 2);
  const loadSeqRef = useRef(0);

  const markBusy = (id: string, busy: boolean) => {
    setBusyIds((prev) => {
      const next = new Set(prev);
      if (busy) next.add(id);
      else next.delete(id);
      return next;
    });
  };
  const anyBusy = busyIds.size > 0;

  const loadAll = async () => {
    const seq = ++loadSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      const [dupList, fixList] = await Promise.all([getDuplicates(), getHygieneFixes()]);
      if (seq !== loadSeqRef.current) return;
      setClusters(dupList);
      setFixes(fixList);
    } catch (err) {
      if (seq !== loadSeqRef.current) return;
      setError(err instanceof Error ? err.message : 'Failed to load duplicates');
    } finally {
      if (seq === loadSeqRef.current) setLoading(false);
    }
  };

  useEffect(() => {
    if (!open) {
      loadSeqRef.current += 1;
      return;
    }
    setError(null);
    setBatchMessage(null);
    setSelections({});
    if (manualContactIds && manualContactIds.length >= 2) {
      loadSeqRef.current += 1;
      setTab('duplicates');
      setClusters([{
        cluster_id: 'manual-selection',
        contacts: manualContactIds,
        confidence: 1,
        reason: `Manual merge of ${manualContactIds.length} selected contacts`,
      }]);
      setFixes([]);
      setLoading(false);
    } else {
      setTab(initialTab);
      loadAll();
    }
  }, [open, initialTab, manualContactIds]);

  const contactById = useMemo(() => new Map(contacts.map((c) => [c.id, c])), [contacts]);
  const visibleClusters = useMemo(
    () => clusters.filter((c) => c.contacts.filter((id) => contactById.has(id)).length >= 2),
    [clusters, contactById],
  );
  const exactClusters = useMemo(() => visibleClusters.filter((c) => c.confidence >= 1), [visibleClusters]);
  const fuzzyClusters = useMemo(() => visibleClusters.filter((c) => c.confidence < 1), [visibleClusters]);
  const safeFixesCount = useMemo(
    () => fixes.filter((f) => f.issue_type !== 'empty_stub').length,
    [fixes],
  );

  if (!open) return null;

  const updateSelection = (clusterId: string, patch: Partial<ClusterSelection>, fallbackPrimaryId: string) => {
    setSelections((prev) => {
      const cur = prev[clusterId] ?? { primaryId: fallbackPrimaryId };
      return { ...prev, [clusterId]: { ...cur, ...patch } };
    });
  };

  const handleMerge = async (cluster: DuplicateCluster, members: CanonicalContact[]) => {
    markBusy(cluster.cluster_id, true);
    setError(null);
    setBatchMessage(null);
    try {
      const sel = selections[cluster.cluster_id] ?? { primaryId: members[0].id };
      const union = members.length >= 2 ? buildUnionMergedContact(members, sel) : undefined;
      if (cluster.cluster_id === 'manual-selection' && union) {
        let partialStarted = false;
        try {
          await updateContact(union.id, union);
          partialStarted = true;
          await Promise.all(members.filter((m) => m.id !== union.id).map((m) => deleteContact(m.id)));
          onMerged();
          onClose();
        } catch (err) {
          if (partialStarted) onMerged();
          throw err;
        }
      } else {
        await mergeContacts(cluster.cluster_id, union);
        setClusters((prev) => prev.filter((c) => c.cluster_id !== cluster.cluster_id));
        onMerged();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Merge failed');
    } finally {
      markBusy(cluster.cluster_id, false);
    }
  };

  const handleMergeAllExact = async () => {
    markBusy('__merge_exact__', true);
    setError(null);
    setBatchMessage(null);
    try {
      const res = await mergeExactDuplicates();
      setBatchMessage(
        `Merged ${res.merged_clusters} exact cluster(s) (${res.removed_contacts} duplicate(s) removed)${
          res.backup_filename ? ` · Backup saved` : ''
        }.`,
      );
      await loadAll();
      onMerged();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Batch merge failed');
    } finally {
      markBusy('__merge_exact__', false);
    }
  };

  const handleIgnore = async (cluster: DuplicateCluster) => {
    markBusy(cluster.cluster_id, true);
    setError(null);
    try {
      await ignoreDuplicate(cluster.contacts);
      setClusters((prev) => prev.filter((c) => c.cluster_id !== cluster.cluster_id));
      onMerged();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to dismiss duplicate');
    } finally {
      markBusy(cluster.cluster_id, false);
    }
  };

  const handleApplyFix = async (issue: HygieneIssue) => {
    const key = `${issue.contact_id}:${issue.issue_type}`;
    markBusy(key, true);
    setError(null);
    setBatchMessage(null);
    try {
      await applyHygieneFix({ contact_id: issue.contact_id, issue_type: issue.issue_type });
      setFixes((prev) => prev.filter((f) => !(f.contact_id === issue.contact_id && f.issue_type === issue.issue_type)));
      onMerged();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to apply fix');
    } finally {
      markBusy(key, false);
    }
  };

  const handleFixAllSafe = async () => {
    markBusy('__fix_all__', true);
    setError(null);
    setBatchMessage(null);
    try {
      const res = await applyHygieneFix({ fix_all: true });
      setBatchMessage(`Cleaned ${res.fixed_count} contact(s).`);
      await loadAll();
      onMerged();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to apply fixes');
    } finally {
      markBusy('__fix_all__', false);
    }
  };

  const mergedPreviewByCluster = useMemo(() => {
    const map = new Map<string, CanonicalContact>();
    for (const cluster of visibleClusters) {
      const members = cluster.contacts
        .map((id) => contactById.get(id))
        .filter((c): c is CanonicalContact => Boolean(c));
      if (members.length < 2) continue;
      const sel = selections[cluster.cluster_id] ?? { primaryId: members[0].id };
      map.set(cluster.cluster_id, buildUnionMergedContact(members, sel));
    }
    return map;
  }, [visibleClusters, contactById, selections]);

  const renderClusterCard = (cluster: DuplicateCluster) => {
    const members = cluster.contacts
      .map((id) => contactById.get(id))
      .filter((c): c is CanonicalContact => Boolean(c));
    if (members.length < 2) return null;

    const sel = selections[cluster.cluster_id] ?? { primaryId: members[0].id };
    const union = mergedPreviewByCluster.get(cluster.cluster_id) ?? buildUnionMergedContact(members, sel);
    const isBusy = busyIds.has(cluster.cluster_id) || busyIds.has('__merge_exact__');
    const manualCluster = cluster.cluster_id === 'manual-selection';

    const distinctNames = Array.from(
      new Map(members.map((m) => [`${m.first_name} ${m.last_name}`.trim().toLowerCase(), m])).values(),
    ).filter((m) => `${m.first_name} ${m.last_name}`.trim());
    const distinctCompanies = Array.from(
      new Map(members.filter((m) => m.company?.trim()).map((m) => [m.company!.trim().toLowerCase(), m])).values(),
    );
    const distinctTitles = Array.from(
      new Map(members.filter((m) => m.title?.trim()).map((m) => [m.title!.trim().toLowerCase(), m])).values(),
    );

    return (
      <div key={cluster.cluster_id} className="border border-slate-200 dark:border-slate-700/80 rounded-xl overflow-hidden">
        <div className="px-4 py-3 bg-slate-50 dark:bg-slate-900/60 border-b border-slate-200 dark:border-slate-700/80 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <span
              className={`px-2 py-0.5 rounded-full text-xs font-bold ${
                manualCluster
                  ? 'bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300'
                  : cluster.confidence >= 1
                    ? 'bg-emerald-100 dark:bg-emerald-500/20 text-emerald-700 dark:text-emerald-300'
                    : 'bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-300'
              }`}
            >
              {manualCluster ? 'Manual Selection' : `${Math.round(cluster.confidence * 100)}% Match`}
            </span>
            <span className="text-xs text-slate-600 dark:text-slate-400 font-medium">{cluster.reason}</span>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {!manualCluster && (
              <button
                type="button"
                onClick={() => handleIgnore(cluster)}
                disabled={isBusy}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-300 dark:border-slate-700 bg-white dark:bg-[#111827] text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-60"
              >
                <Ban className="w-3.5 h-3.5" /> Not a Duplicate
              </button>
            )}
            <button
              type="button"
              onClick={() => handleMerge(cluster, members)}
              disabled={isBusy}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-60"
            >
              {isBusy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <GitMerge className="w-3.5 h-3.5" />} Merge
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 divide-y md:divide-y-0 md:divide-x divide-slate-200 dark:divide-slate-800">
          {members.map((c) => {
            const isPrimary = sel.primaryId === c.id;
            return (
              <div
                key={c.id}
                className={`p-4 space-y-2 text-xs transition-colors ${
                  isPrimary ? 'bg-blue-50/30 dark:bg-blue-500/5' : ''
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <ContactAvatar contact={c} size="sm" selected={isPrimary} />
                    <span className="font-bold text-sm text-slate-900 dark:text-slate-100 truncate">
                      {c.first_name} {c.last_name}
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={() => updateSelection(cluster.cluster_id, { primaryId: c.id }, members[0].id)}
                    className={`px-2 py-0.5 rounded text-[11px] font-semibold shrink-0 transition ${
                      isPrimary
                        ? 'bg-blue-600 text-white'
                        : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 hover:bg-slate-200 dark:hover:bg-slate-700'
                    }`}
                  >
                    {isPrimary ? 'Primary' : 'Set as Primary'}
                  </button>
                </div>
                <ProviderBadges contact={c} compact />
                <div className="text-slate-600 dark:text-slate-400">
                  {[c.title, c.company].filter(Boolean).join(' · ') || 'No company / title'}
                </div>
                <div className="space-y-1 pt-1">
                  <div>
                    <span className="font-semibold text-slate-500 dark:text-slate-400">Emails: </span>
                    {c.emails.map((e) => e.email).join(', ') || '—'}
                  </div>
                  <div>
                    <span className="font-semibold text-slate-500 dark:text-slate-400">Phones: </span>
                    <span className="font-mono">{c.phones.map((p) => p.number).join(', ') || '—'}</span>
                  </div>
                  <div>
                    <span className="font-semibold text-slate-500 dark:text-slate-400">Groups: </span>
                    {(c.groups ?? []).length > 0 ? `${(c.groups ?? []).length} assigned` : '—'}
                  </div>
                  {c.notes && <div className="text-slate-500 dark:text-slate-400 italic pt-1">“{c.notes}”</div>}
                </div>
              </div>
            );
          })}
        </div>

        {(distinctNames.length > 1 || distinctCompanies.length > 1 || distinctTitles.length > 1) && (
          <div className="px-4 py-2.5 bg-slate-50/70 dark:bg-slate-900/40 border-t border-slate-200 dark:border-slate-800 flex flex-wrap items-center gap-x-5 gap-y-2 text-[11px]">
            {distinctNames.length > 1 && (
              <div className="flex items-center gap-1.5">
                <span className="font-semibold text-slate-500 dark:text-slate-400">Keep Name:</span>
                {distinctNames.map((m) => {
                  const active = (sel.nameSourceId ?? sel.primaryId) === m.id;
                  return (
                    <button
                      key={m.id}
                      type="button"
                      onClick={() => updateSelection(cluster.cluster_id, { nameSourceId: m.id }, members[0].id)}
                      className={`px-2 py-0.5 rounded border transition ${
                        active
                          ? 'border-blue-500 bg-blue-50 dark:bg-blue-500/20 text-blue-700 dark:text-blue-200 font-semibold'
                          : 'border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800'
                      }`}
                    >
                      {m.first_name} {m.last_name}
                    </button>
                  );
                })}
              </div>
            )}
            {distinctCompanies.length > 1 && (
              <div className="flex items-center gap-1.5">
                <span className="font-semibold text-slate-500 dark:text-slate-400">Company:</span>
                {distinctCompanies.map((m) => {
                  const active = (sel.companySourceId ?? sel.primaryId) === m.id;
                  return (
                    <button
                      key={m.id}
                      type="button"
                      onClick={() => updateSelection(cluster.cluster_id, { companySourceId: m.id }, members[0].id)}
                      className={`px-2 py-0.5 rounded border transition ${
                        active
                          ? 'border-blue-500 bg-blue-50 dark:bg-blue-500/20 text-blue-700 dark:text-blue-200 font-semibold'
                          : 'border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800'
                      }`}
                    >
                      {m.company}
                    </button>
                  );
                })}
              </div>
            )}
            {distinctTitles.length > 1 && (
              <div className="flex items-center gap-1.5">
                <span className="font-semibold text-slate-500 dark:text-slate-400">Title:</span>
                {distinctTitles.map((m) => {
                  const active = (sel.titleSourceId ?? sel.primaryId) === m.id;
                  return (
                    <button
                      key={m.id}
                      type="button"
                      onClick={() => updateSelection(cluster.cluster_id, { titleSourceId: m.id }, members[0].id)}
                      className={`px-2 py-0.5 rounded border transition ${
                        active
                          ? 'border-blue-500 bg-blue-50 dark:bg-blue-500/20 text-blue-700 dark:text-blue-200 font-semibold'
                          : 'border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800'
                      }`}
                    >
                      {m.title}
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        )}

        <div className="px-4 py-2.5 bg-blue-50/60 dark:bg-blue-500/15 border-t border-blue-100 dark:border-blue-500/20 text-[11px] text-blue-900 dark:text-blue-200 flex flex-wrap items-center gap-x-4 gap-y-1.5">
          <span className="font-bold uppercase tracking-wide text-blue-700 dark:text-blue-300">Merged Preview:</span>
          <span className="font-semibold">{union.first_name} {union.last_name}</span>
          {(union.title || union.company) && (
            <span className="text-blue-800/80 dark:text-blue-200/80">
              {[union.title, union.company].filter(Boolean).join(' · ')}
            </span>
          )}
          <ProviderBadges contact={union} compact />
          <span>{union.emails.length} email(s)</span>
          <span>{union.phones.length} phone(s)</span>
          <span>{(union.groups ?? []).length} group(s)</span>
          <span>{union.notes ? 'Combined distinct notes' : 'No notes'}</span>
        </div>
      </div>
    );
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/50 dark:bg-slate-950/70 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="bg-white dark:bg-[#111827] rounded-2xl shadow-2xl border border-slate-200 dark:border-slate-700/80 w-full max-w-4xl max-h-[85vh] flex flex-col overflow-hidden">
        <div className="px-6 py-4 border-b border-slate-200 dark:border-slate-700/80 flex items-center justify-between shrink-0">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-rose-50 dark:bg-rose-500/15 text-rose-600 dark:text-rose-400 flex items-center justify-center">
              <GitMerge className="w-4 h-4" />
            </div>
            <div>
              <h2 className="text-base font-bold text-slate-900 dark:text-slate-100">
                {isManual ? 'Manual Contact Merge' : 'Merge & Fix'}
              </h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                Preview merged results, batch-merge exact matches, or clean up contact formatting
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            {!isManual && (
              <button
                type="button"
                onClick={loadAll}
                className="p-2 text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200"
                title="Refresh"
              >
                <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
              </button>
            )}
            <button
              type="button"
              onClick={onClose}
              className="p-2 text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {!isManual && (
          <div className="px-6 pt-2.5 border-b border-slate-200 dark:border-slate-700/80 bg-slate-50/70 dark:bg-slate-900/60 flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => setTab('duplicates')}
              className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-semibold border-b-2 transition ${
                tab === 'duplicates'
                  ? 'border-blue-600 text-blue-700 dark:text-blue-300 bg-white dark:bg-[#111827] rounded-t-lg'
                  : 'border-transparent text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-100'
              }`}
            >
              <GitMerge className="w-3.5 h-3.5" /> Duplicates
              <span className="px-1.5 py-0.5 rounded-full text-[10px] bg-slate-200/80 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                {visibleClusters.length}
              </span>
            </button>
            <button
              type="button"
              onClick={() => setTab('fixes')}
              className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-semibold border-b-2 transition ${
                tab === 'fixes'
                  ? 'border-blue-600 text-blue-700 dark:text-blue-300 bg-white dark:bg-[#111827] rounded-t-lg'
                  : 'border-transparent text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-100'
              }`}
            >
              <Wand2 className="w-3.5 h-3.5" /> Fix &amp; Clean Up
              <span className="px-1.5 py-0.5 rounded-full text-[10px] bg-slate-200/80 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                {fixes.length}
              </span>
            </button>
          </div>
        )}

        <div className="flex-1 overflow-y-auto custom-scrollbar p-6 space-y-5">
          {error && (
            <div className="text-xs text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 rounded-lg p-3">
              {error}
            </div>
          )}
          {batchMessage && (
            <div className="text-xs text-emerald-700 dark:text-emerald-300 bg-emerald-50 dark:bg-emerald-500/15 border border-emerald-200 dark:border-emerald-500/30 rounded-lg p-3 flex items-center gap-2">
              <CheckCircle2 className="w-4 h-4 shrink-0" />
              <span>{batchMessage}</span>
            </div>
          )}

          {loading ? (
            <div className="py-12 flex items-center justify-center gap-2 text-sm text-slate-500 dark:text-slate-400">
              <Loader2 className="w-4 h-4 animate-spin" /> Scanning contacts...
            </div>
          ) : tab === 'duplicates' ? (
            visibleClusters.length === 0 ? (
              <div className="py-12 text-center space-y-2">
                <CheckCircle2 className="w-10 h-10 text-emerald-500 mx-auto" />
                <p className="text-sm font-semibold text-slate-800 dark:text-slate-200">No duplicate clusters detected</p>
                <p className="text-xs text-slate-500 dark:text-slate-400">All synced contacts are clean and deduplicated.</p>
              </div>
            ) : (
              <div className="space-y-6">
                {exactClusters.length > 0 && (
                  <div className="space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <h3 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400">
                          {isManual ? 'Selected Contacts' : `Exact Matches (${exactClusters.length})`}
                        </h3>
                        {!isManual && (
                          <p className="text-[11px] text-slate-500 dark:text-slate-400">
                            Matched by identical email or phone number. A backup snapshot is saved automatically before batch merging.
                          </p>
                        )}
                      </div>
                      {!isManual && exactClusters.length > 1 && (
                        <button
                          type="button"
                          onClick={handleMergeAllExact}
                          disabled={anyBusy}
                          className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-emerald-600 text-white hover:bg-emerald-700 disabled:opacity-60"
                        >
                          {busyIds.has('__merge_exact__') ? (
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          ) : (
                            <Sparkles className="w-3.5 h-3.5" />
                          )}
                          Merge All Exact Matches ({exactClusters.length})
                        </button>
                      )}
                    </div>
                    <div className="space-y-4">{exactClusters.map(renderClusterCard)}</div>
                  </div>
                )}

                {fuzzyClusters.length > 0 && (
                  <div className="space-y-3">
                    <div>
                      <h3 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400">
                        Possible Matches ({fuzzyClusters.length})
                      </h3>
                      <p className="text-[11px] text-slate-500 dark:text-slate-400">
                        Matched by similar or swapped names—review before merging.
                      </p>
                    </div>
                    <div className="space-y-4">{fuzzyClusters.map(renderClusterCard)}</div>
                  </div>
                )}
              </div>
            )
          ) : fixes.length === 0 ? (
            <div className="py-12 text-center space-y-2">
              <CheckCircle2 className="w-10 h-10 text-emerald-500 mx-auto" />
              <p className="text-sm font-semibold text-slate-800 dark:text-slate-200">No formatting or cleanup issues found</p>
              <p className="text-xs text-slate-500 dark:text-slate-400">Phone numbers and contact fields look clean.</p>
            </div>
          ) : (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs text-slate-600 dark:text-slate-400">
                  Clean up duplicate fields inside individual contacts, standardize phone numbers, or remove empty cards.
                </p>
                {safeFixesCount > 1 && (
                  <button
                    type="button"
                    onClick={handleFixAllSafe}
                    disabled={anyBusy}
                    className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-60"
                  >
                    {busyIds.has('__fix_all__') ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Wand2 className="w-3.5 h-3.5" />}
                    Fix All Safe Issues ({safeFixesCount})
                  </button>
                )}
              </div>
              <div className="divide-y divide-slate-200 dark:divide-slate-800 border border-slate-200 dark:border-slate-700/80 rounded-xl overflow-hidden">
                {fixes.map((issue) => {
                  const key = `${issue.contact_id}:${issue.issue_type}`;
                  const isBusy = busyIds.has(key) || busyIds.has('__fix_all__');
                  const isStub = issue.issue_type === 'empty_stub';
                  return (
                    <div key={key} className="p-4 flex items-center justify-between gap-4 bg-white dark:bg-[#111827]">
                      <div className="min-w-0">
                        <div className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">{issue.contact_name}</div>
                        <div className="text-xs text-slate-700 dark:text-slate-300 mt-0.5">{issue.summary}</div>
                        <div className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5 truncate">{issue.details}</div>
                      </div>
                      <button
                        type="button"
                        onClick={() => handleApplyFix(issue)}
                        disabled={isBusy}
                        className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold shrink-0 disabled:opacity-60 ${
                          isStub
                            ? 'border border-rose-300 dark:border-rose-500/40 text-rose-700 dark:text-rose-300 hover:bg-rose-50 dark:hover:bg-rose-500/15'
                            : 'bg-blue-600 text-white hover:bg-blue-700'
                        }`}
                      >
                        {isBusy ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : isStub ? (
                          <Trash2 className="w-3.5 h-3.5" />
                        ) : (
                          <Wand2 className="w-3.5 h-3.5" />
                        )}
                        {isStub ? 'Remove' : 'Fix'}
                      </button>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
