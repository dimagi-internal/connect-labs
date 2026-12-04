/**
 * The app's multimedia in the player: question images, audio and video, and menu icons.
 *
 * Formplayer names media by the app's own `jr://file/...` paths (`caption_image`, `caption_audio`,
 * `caption_video`, `help_*` on a question; `imageUri` on a menu command; `![..](jr://...)` in
 * markdown). The player turns a path into labs' media URL for this opportunity and app
 * (`connect_web/api.py` `MediaView`), which reads the file from the build the worker runs. Any
 * other kind of URL is not shown: the player never loads a file from a third party.
 */

import React, { createContext, useContext, useState } from 'react';

/** `jr://file/...` → labs' URL for it, or null (not an app media path, or no media endpoint). */
export type MediaResolver = (path: string | null | undefined) => string | null;

export function mediaResolver(
  endpoint: string | null | undefined,
): MediaResolver {
  return (path) => {
    if (!endpoint || typeof path !== 'string') return null;
    const p = path.trim();
    if (!/^jr:\/\/file\/[^\s?#]/.test(p) || p.length > 510) return null;
    const sep = endpoint.includes('?') ? '&' : '?';
    return `${endpoint}${sep}path=${encodeURIComponent(p)}`;
  };
}

export const MediaContext = createContext<MediaResolver>(() => null);

export function useMedia(): MediaResolver {
  return useContext(MediaContext);
}

/** An image from the app; hidden (with a short note) if it can't be loaded. */
export function MediaImage({
  path,
  alt = '',
  className = 'cc-media-img',
}: {
  path?: string | null;
  alt?: string;
  className?: string;
}) {
  const resolve = useMedia();
  // Which URL failed, not just "failed": a reused component given another image tries it.
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const src = resolve(path);
  if (!src) return null;
  if (failedSrc === src)
    return (
      <span className="cc-media-note">The picture couldn't be loaded.</span>
    );
  return (
    <img
      src={src}
      alt={alt}
      loading="lazy"
      decoding="async"
      className={className}
      onError={() => setFailedSrc(src)}
      data-media="image"
    />
  );
}

/**
 * Another surface's audio control (a big "Listen" button, say) in place of the browser's own
 * player; null draws `<audio controls>`.
 */
export const AudioButtonContext = createContext<React.ComponentType<{
  src: string;
}> | null>(null);

/** The image, audio and video attached to a caption (or to its help text). */
export function CaptionMedia({
  image,
  audio,
  video,
  alt,
}: {
  image?: string | null;
  audio?: string | null;
  video?: string | null;
  alt?: string;
}) {
  const resolve = useMedia();
  const AudioButton = useContext(AudioButtonContext);
  const audioSrc = resolve(audio);
  const videoSrc = resolve(video);
  if (!resolve(image) && !audioSrc && !videoSrc) return null;
  return (
    <span style={{ display: 'block' }}>
      <MediaImage path={image} alt={alt} />
      {audioSrc && AudioButton && <AudioButton src={audioSrc} />}
      {audioSrc && !AudioButton && (
        <audio
          controls
          preload="none"
          src={audioSrc}
          className="cc-media-audio"
          data-media="audio"
        >
          <a href={audioSrc}>Play the audio</a>
        </audio>
      )}
      {videoSrc && (
        <video
          controls
          playsInline
          preload="metadata"
          src={videoSrc}
          className="cc-media-video"
          data-media="video"
        >
          <a href={videoSrc}>Play the video</a>
        </video>
      )}
    </span>
  );
}
