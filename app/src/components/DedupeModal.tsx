import React, { useEffect, useState } from 'react';
import { Ban, CheckCircle2, GitMerge, Loader2, RefreshCw, X } from 'lucide-react';
import { deleteContact, getDuplicates, ignoreDuplicate, mergeContacts, updateContact } from '../api';
import { CanonicalContact, DuplicateCluster, ProviderLink } from '../types';
import { ProviderBadges } from './InspectorHelpers';

interface DedupeModalProps {
  open: boolean;
  contacts: CanonicalContact[];
  manualContactIds?: string[] | null;
  onClose: () => void;
  onMerged: () => void;
}

function buildUnionMergedContact(members: CanonicalContact[]): CanonicalContact {
  const [primary, ...rest] = members;
  const emails = [...primary.emails];
  const phones = [...primary.phones];
  const addresses = [...primary.addresses];
  const groups = new Set<string>(primary.groups ?? []);
  const notes = new Set<string>(primary.notes?.trim() ? [primary.notes.trim()] : []);
  const sourceAccounts: Record<string, string> = { ...(primary.source_accounts ?? {}) };
  const links: Record<string, ProviderLink> = { ...(primary.links ?? {}) };
  let company = primary.company;
  let title = primary.title;
  let pinned = Boolean(primary.pinned);

  for (const m of rest) {
    m.emails.forEach((e) => {
      if (!emails.some((x) => x.email.toLowerCase() === e.email.toLowerCase())) emails.push(e);
    });
    m.phones.forEach((p) => {
      if (!phones.some((x) => x.number.replace(/\D/g, '') === p.number.replace(/\D/g, ''))) phones.push(p);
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
    ...primary, company, title, emails, phones, addresses,
    groups: Array.from(groups),
    notes: Array.from(notes).join('\n---\n') || null,
    source_accounts: sourceAccounts, links, pinned,
  };
}

export const DedupeModal: React.FC<DedupeModalProps> = ({ open, contacts, manualContactIds, onClose, onMerged }) => {
  const [clusters, setClusters] = useState<DuplicateCluster[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const isManual = Boolean(manualContactIds && manualContactIds.length >= 2);

  const loadClusters = async () => {
    setLoading(true);
    setError(null);
    try { setClusters(await getDuplicates()); }
    catch (err) { setError(err instanceof Error ? err.message : 'Failed to load duplicates'); }
    finally { setLoading(false); }
  };

  useEffect(() => {
    if (!open) return;
    setError(null);
    if (manualContactIds && manualContactIds.length >= 2) {
      setClusters([{
        cluster_id: 'manual-selection',
        contacts: manualContactIds,
        confidence: 1,
        reason: `Manual merge of ${manualContactIds.length} selected contacts`,
      }]);
      setLoading(false);
    } else {
      loadClusters();
    }
  }, [open, manualContactIds]);

  if (!open) return null;

  const contactById = new Map(contacts.map((c) => [c.id, c]));

  const handleMerge = async (cluster: DuplicateCluster, members: CanonicalContact[]) => {
    setBusyId(cluster.cluster_id);
    setError(null);
    try {
      const union = members.length >= 2 ? buildUnionMergedContact(members) : undefined;
      if (cluster.cluster_id === 'manual-selection' && union) {
        await updateContact(union.id, union);
        await Promise.all(members.slice(1).map((m) => deleteContact(m.id)));
        onMerged();
        onClose();
      } else {
        await mergeContacts(cluster.cluster_id, union);
        setClusters((prev) => prev.filter((c) => c.cluster_id !== cluster.cluster_id));
        onMerged();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Merge failed');
    } finally {
      setBusyId(null);
    }
  };

  const handleIgnore = async (cluster: DuplicateCluster) => {
    setBusyId(cluster.cluster_id);
    setError(null);
    try {
      await ignoreDuplicate(cluster.contacts);
      setClusters((prev) => prev.filter((c) => c.cluster_id !== cluster.cluster_id));
      onMerged();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to dismiss duplicate');
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/50 dark:bg-slate-950/70 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="bg-white dark:bg-[#111827] rounded-2xl shadow-2xl border border-slate-200 dark:border-slate-700/80 w-full max-w-4xl max-h-[85vh] flex flex-col overflow-hidden">
        <div className="px-6 py-4 border-b border-slate-200 dark:border-slate-700/80 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-rose-50 dark:bg-rose-500/15 text-rose-600 dark:text-rose-400 flex items-center justify-center"><GitMerge className="w-4 h-4" /></div>
            <div>
              <h2 className="text-base font-bold text-slate-900 dark:text-slate-100">{isManual ? 'Manual Contact Merge' : 'Duplicate Resolution'}</h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">Union-merges unique phones, emails, groups & distinct notes by default</p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            {!isManual && (
              <button type="button" onClick={loadClusters} className="p-2 text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200" title="Refresh">
                <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
              </button>
            )}
            <button type="button" onClick={onClose} className="p-2 text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200"><X className="w-4 h-4" /></button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto custom-scrollbar p-6 space-y-5">
          {error && <div className="text-xs text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 rounded-lg p-3">{error}</div>}
          {loading ? (
            <div className="py-12 flex items-center justify-center gap-2 text-sm text-slate-500 dark:text-slate-400"><Loader2 className="w-4 h-4 animate-spin" /> Scanning for duplicates...</div>
          ) : clusters.length === 0 ? (
            <div className="py-12 text-center space-y-2">
              <CheckCircle2 className="w-10 h-10 text-emerald-500 mx-auto" />
              <p className="text-sm font-semibold text-slate-800 dark:text-slate-200">No duplicate clusters detected</p>
              <p className="text-xs text-slate-500 dark:text-slate-400">All synced contacts are clean and deduplicated.</p>
            </div>
          ) : (
            clusters.map((cluster) => {
              const members = cluster.contacts.map((id) => contactById.get(id)).filter((c): c is CanonicalContact => Boolean(c));
              const union = members.length >= 2 ? buildUnionMergedContact(members) : null;
              const isBusy = busyId === cluster.cluster_id;
              const manualCluster = cluster.cluster_id === 'manual-selection';
              return (
                <div key={cluster.cluster_id} className="border border-slate-200 dark:border-slate-700/80 rounded-xl overflow-hidden">
                  <div className="px-4 py-3 bg-slate-50 dark:bg-slate-900/60 border-b border-slate-200 dark:border-slate-700/80 flex items-center justify-between gap-3">
                    <div className="flex items-center gap-2">
                      <span className={`px-2 py-0.5 rounded-full text-xs font-bold ${manualCluster ? 'bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300' : 'bg-rose-100 dark:bg-rose-500/20 text-rose-700 dark:text-rose-300'}`}>
                        {manualCluster ? 'Manual Selection' : `${Math.round(cluster.confidence * 100)}% Match`}
                      </span>
                      <span className="text-xs text-slate-600 dark:text-slate-400 font-medium">{cluster.reason}</span>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      {!manualCluster && (
                        <button type="button" onClick={() => handleIgnore(cluster)} disabled={isBusy}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-300 dark:border-slate-700 bg-white dark:bg-[#111827] text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-60">
                          <Ban className="w-3.5 h-3.5" /> Not a Duplicate
                        </button>
                      )}
                      <button type="button" onClick={() => handleMerge(cluster, members)} disabled={isBusy || members.length < 2}
                        className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-60">
                        {isBusy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <GitMerge className="w-3.5 h-3.5" />} Union Merge
                      </button>
                    </div>
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 divide-y md:divide-y-0 md:divide-x divide-slate-200 dark:divide-slate-800">
                    {members.map((c, idx) => (
                      <div key={c.id} className="p-4 space-y-2 text-xs">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-bold text-sm text-slate-900 dark:text-slate-100">{c.first_name} {c.last_name}</span>
                          <span className="px-2 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 font-semibold shrink-0">{idx === 0 ? 'Primary' : `Contact #${idx + 1}`}</span>
                        </div>
                        <ProviderBadges contact={c} compact />
                        <div className="text-slate-600 dark:text-slate-400">{[c.title, c.company].filter(Boolean).join(' · ') || 'No company / title'}</div>
                        <div className="space-y-1 pt-1">
                          <div><span className="font-semibold text-slate-500 dark:text-slate-400">Emails: </span>{c.emails.map((e) => e.email).join(', ') || '—'}</div>
                          <div><span className="font-semibold text-slate-500 dark:text-slate-400">Phones: </span><span className="font-mono">{c.phones.map((p) => p.number).join(', ') || '—'}</span></div>
                          <div><span className="font-semibold text-slate-500 dark:text-slate-400">Groups: </span>{(c.groups ?? []).length > 0 ? `${(c.groups ?? []).length} assigned` : '—'}</div>
                          {c.notes && <div className="text-slate-500 dark:text-slate-400 italic pt-1">“{c.notes}”</div>}
                        </div>
                      </div>
                    ))}
                  </div>
                  {union && (
                    <div className="px-4 py-2.5 bg-blue-50/60 dark:bg-blue-500/15 border-t border-blue-100 text-[11px] text-blue-900 dark:text-blue-200 flex flex-wrap items-center gap-x-4 gap-y-1.5">
                      <span className="font-bold uppercase tracking-wide text-blue-700 dark:text-blue-300">Union Result:</span>
                      <ProviderBadges contact={union} compact />
                      <span>{union.emails.length} email(s)</span>
                      <span>{union.phones.length} phone(s)</span>
                      <span>{(union.groups ?? []).length} group(s)</span>
                      <span>{union.notes ? 'Combined distinct notes' : 'No notes'}</span>
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
};
