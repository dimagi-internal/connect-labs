/**
 * The Android app's icons (commcare-android's vector drawables, converted to SVG in icons.json),
 * for the default surface's React screens. The Django templates use the same file through the
 * `cwa_icon` template tag (templatetags/connect_web_tags.py).
 */
import React from 'react';
import icons from './icons.json';

type IconSet = Record<string, { viewBox: string; body: string }>;
const ICONS = icons as IconSet;

export function Icon({
  name,
  size = 24,
  color,
  label,
  className,
}: {
  name: string;
  size?: number;
  color?: string;
  label?: string;
  className?: string;
}) {
  const icon = ICONS[name];
  if (!icon) return null;
  return (
    <svg
      className={`cwa-icon${className ? ` ${className}` : ''}`}
      viewBox={icon.viewBox}
      width={size}
      height={size}
      style={color ? { color } : undefined}
      role={label ? 'img' : undefined}
      aria-label={label || undefined}
      aria-hidden={label ? undefined : true}
      focusable="false"
      // Our own file, converted from the app's drawables: no user data reaches it.
      dangerouslySetInnerHTML={{ __html: icon.body }}
    />
  );
}

export const hasIcon = (name: string) => Boolean(ICONS[name]);
