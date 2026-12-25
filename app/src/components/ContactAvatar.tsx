import React, { useEffect, useState } from 'react';
import { Camera, Loader2 } from 'lucide-react';
import { CanonicalContact } from '../types';
import { resolveAvatarUrl } from '../api';

const PALETTES = [
  'bg-blue-50 text-blue-700 ring-blue-200/80 dark:bg-blue-500/15 dark:text-blue-300 dark:ring-blue-500/30',
  'bg-emerald-50 text-emerald-700 ring-emerald-200/80 dark:bg-emerald-500/15 dark:text-emerald-300 dark:ring-emerald-500/30',
  'bg-violet-50 text-violet-700 ring-violet-200/80 dark:bg-violet-500/15 dark:text-violet-300 dark:ring-violet-500/30',
  'bg-amber-50 text-amber-700 ring-amber-200/80 dark:bg-amber-500/15 dark:text-amber-300 dark:ring-amber-500/30',
  'bg-rose-50 text-rose-700 ring-rose-200/80 dark:bg-rose-500/15 dark:text-rose-300 dark:ring-rose-500/30',
  'bg-cyan-50 text-cyan-700 ring-cyan-200/80 dark:bg-cyan-500/15 dark:text-cyan-300 dark:ring-cyan-500/30',
  'bg-indigo-50 text-indigo-700 ring-indigo-200/80 dark:bg-indigo-500/15 dark:text-indigo-300 dark:ring-indigo-500/30',
  'bg-teal-50 text-teal-700 ring-teal-200/80 dark:bg-teal-500/15 dark:text-teal-300 dark:ring-teal-500/30',
];

const SIZE_CLASSES: Record<'sm' | 'md' | 'lg', string> = {
  sm: 'w-7 h-7 rounded-lg text-[10px]',
  md: 'w-10 h-10 rounded-xl text-xs',
  lg: 'w-11 h-11 rounded-xl text-sm',
};

const getInitials = (c: CanonicalContact): string =>
  (`${c.first_name?.[0] ?? ''}${c.last_name?.[0] ?? ''}`.trim() || c.company?.[0] || '?').toUpperCase();

const paletteFor = (seed: string): string => {
  let hash = 0;
  for (let i = 0; i < seed.length; i += 1) {
    hash = ((hash << 5) - hash + seed.charCodeAt(i)) | 0;
  }
  return PALETTES[Math.abs(hash) % PALETTES.length];
};

interface ContactAvatarProps {
  contact: CanonicalContact;
  size?: 'sm' | 'md' | 'lg';
  selected?: boolean;
  uploading?: boolean;
  onClick?: () => void;
  title?: string;
}

export const ContactAvatar: React.FC<ContactAvatarProps> = ({
  contact,
  size = 'sm',
  selected = false,
  uploading = false,
  onClick,
  title,
}) => {
  const src = resolveAvatarUrl(contact.photo_url || contact.avatar_url);
  const [imgFailed, setImgFailed] = useState(false);

  useEffect(() => {
    setImgFailed(false);
  }, [src]);

  const showImage = Boolean(src) && !imgFailed;
  const seed = contact.id || `${contact.first_name}${contact.last_name}${contact.company ?? ''}`;
  const fallbackPalette = selected
    ? 'bg-blue-50 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300 ring-blue-300/90 dark:ring-blue-500/40'
    : paletteFor(seed);

  const label = `${contact.first_name} ${contact.last_name}`.trim() || contact.company || 'Contact';
  const baseClass = `relative overflow-hidden flex items-center justify-center font-semibold shrink-0 ring-1 ring-inset transition-colors ${SIZE_CLASSES[size]} ${
    showImage ? 'bg-slate-100 dark:bg-slate-800 ring-slate-200/90 dark:ring-slate-700/80' : fallbackPalette
  }`;

  const content = (
    <>
      {showImage ? (
        <img
          src={src!}
          alt={label}
          onError={() => setImgFailed(true)}
          className="w-full h-full object-cover"
          loading="lazy"
        />
      ) : (
        <span>{getInitials(contact)}</span>
      )}
      {onClick && (
        <span
          className={`absolute inset-0 flex items-center justify-center bg-slate-900/50 text-white transition-opacity ${
            uploading ? 'opacity-100' : 'opacity-0 group-hover/avatar:opacity-100 group-focus-visible/avatar:opacity-100'
          }`}
        >
          {uploading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Camera className="w-3.5 h-3.5" />}
        </span>
      )}
    </>
  );

  if (onClick) {
    return (
      <button
        type="button"
        onClick={onClick}
        disabled={uploading}
        title={title ?? 'Upload contact photo'}
        aria-label={title ?? `Upload photo for ${label}`}
        className={`group/avatar ${baseClass} cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500`}
      >
        {content}
      </button>
    );
  }

  return (
    <div className={baseClass} title={title}>
      {content}
    </div>
  );
};
