import React from 'react';
import {
  AbsoluteFill,
  Audio,
  Img,
  OffthreadVideo,
  Sequence,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig
} from 'remotion';

export type DocumentaryShot = {
  id: string;
  text: string;
  emphasis?: string;
  chapter?: string;
  imageUrl?: string;
  videoUrl?: string;
  background?: string;
  durationInFrames: number;
  startFrame?: number;
  audioUrl?: string;
  sourceLabel?: string;
};

export type DocumentaryProps = {
  title: string;
  subtitle?: string;
  format: 'shorts' | 'long';
  shots: DocumentaryShot[];
  narrationUrl?: string;
  musicUrl?: string;
};

const Shot: React.FC<{shot: DocumentaryShot; index: number}> = ({shot, index}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const enter = spring({frame, fps, config: {damping: 18, stiffness: 90}});
  const zoom = interpolate(frame, [0, Math.max(1, shot.durationInFrames)], [1.04, 1.13], {extrapolateRight: 'clamp'});
  const parts = shot.emphasis ? shot.text.split(shot.emphasis) : [shot.text];
  return (
    <AbsoluteFill style={{backgroundColor: shot.background || '#111827', overflow: 'hidden'}}>
      {shot.imageUrl ? (
        <Img src={shot.imageUrl} style={{width: '100%', height: '100%', objectFit: 'cover', transform: `scale(${zoom})`, opacity: 0.82}} />
      ) : null}
      {shot.videoUrl ? (
        <OffthreadVideo src={shot.videoUrl} style={{position: 'absolute', width: '100%', height: '100%', objectFit: 'cover', opacity: 0.82}} />
      ) : null}
      <AbsoluteFill style={{background: 'linear-gradient(180deg, rgba(5,10,20,.12) 0%, rgba(5,10,20,.18) 38%, rgba(5,10,20,.94) 100%)'}} />
      <div style={{position: 'absolute', top: '7%', left: '7%', right: '7%', color: '#f8fafc', fontFamily: 'Arial, sans-serif', fontSize: 22, letterSpacing: 4, fontWeight: 800, opacity: enter}}>
        {shot.chapter || `CHAPTER ${String(index + 1).padStart(2, '0')}`}
      </div>
      <div style={{position: 'absolute', left: '7%', right: '7%', bottom: '15%', color: 'white', fontFamily: 'Arial, sans-serif', fontSize: 58, lineHeight: 1.22, fontWeight: 900, textShadow: '0 4px 24px rgba(0,0,0,.65)', transform: `translateY(${(1-enter)*40}px)`}}>
        {parts.length === 1 ? shot.text : <>{parts[0]}<span style={{color: '#ffd34e'}}>{shot.emphasis}</span>{parts.slice(1).join(shot.emphasis)}</>}
      </div>
      {shot.sourceLabel ? <div style={{position: 'absolute', bottom: '7%', left: '7%', color: '#cbd5e1', fontSize: 18, fontFamily: 'Arial, sans-serif'}}>แหล่งข้อมูล: {shot.sourceLabel}</div> : null}
    </AbsoluteFill>
  );
};

export const DocumentaryVideo: React.FC<DocumentaryProps> = ({title, subtitle, shots, narrationUrl, musicUrl}) => {
  const {width, height} = useVideoConfig();
  const titleFrames = 75;
  let cursor = titleFrames;
  const sequences = shots.map((shot, index) => {
    const from = shot.startFrame ?? cursor;
    cursor = from + shot.durationInFrames;
    return {...shot, from, index};
  });
  return (
    <AbsoluteFill style={{backgroundColor: '#0b1220', width, height}}>
      <Sequence from={0} durationInFrames={titleFrames}>
        <AbsoluteFill style={{justifyContent: 'center', padding: width * 0.08, background: 'linear-gradient(145deg,#101b2d,#26344b)', color: 'white', fontFamily: 'Arial, sans-serif'}}>
          <div style={{fontSize: 24, letterSpacing: 5, color: '#facc15', fontWeight: 800}}>DOCUMENTARY</div>
          <div style={{fontSize: width > height ? 76 : 88, lineHeight: 1.08, fontWeight: 900, marginTop: 28}}>{title}</div>
          {subtitle ? <div style={{fontSize: 30, lineHeight: 1.4, color: '#cbd5e1', marginTop: 30}}>{subtitle}</div> : null}
        </AbsoluteFill>
      </Sequence>
      {sequences.map((shot) => (
        <Sequence key={shot.id} from={shot.from} durationInFrames={shot.durationInFrames}>
          <Shot shot={shot} index={shot.index} />
          {shot.audioUrl ? <Audio src={shot.audioUrl} /> : null}
        </Sequence>
      ))}
      {narrationUrl ? <Audio src={narrationUrl} /> : null}
      {musicUrl ? <Audio src={musicUrl} volume={0.16} /> : null}
    </AbsoluteFill>
  );
};
