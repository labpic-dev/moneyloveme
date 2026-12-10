import React from 'react';
import {Composition} from 'remotion';
import {DocumentaryVideo, type DocumentaryProps} from './video';

const smokeProps: DocumentaryProps = {
  title: 'สารคดีตัวอย่าง',
  subtitle: 'ระบบสร้างวิดีโอจากข้อมูลและสื่อที่ตรวจสอบแล้ว',
  format: 'shorts',
  shots: [
    {id: 'intro', text: 'เรื่องจริง เริ่มต้นจากหลักฐาน', emphasis: 'หลักฐาน', chapter: 'INTRO', background: '#101b2d', durationInFrames: 90},
    {id: 'research', text: 'รวบรวมข้อมูลจากหลายแหล่งที่เชื่อถือได้', emphasis: 'หลายแหล่ง', chapter: 'RESEARCH', background: '#172a3a', durationInFrames: 105},
    {id: 'story', text: 'เรียบเรียงเป็นเรื่องเล่าที่เข้าใจง่าย', emphasis: 'เรื่องเล่า', chapter: 'STORY', background: '#20243a', durationInFrames: 105}
  ]
};

export const DocumentaryRoot: React.FC = () => (
  <>
    <Composition
      id="DocumentarySmoke"
      component={DocumentaryVideo}
      durationInFrames={375}
      fps={30}
      width={1080}
      height={1920}
      defaultProps={smokeProps}
    />
    <Composition
      id="DocumentaryShorts"
      component={DocumentaryVideo}
      durationInFrames={900}
      fps={30}
      width={1080}
      height={1920}
      defaultProps={smokeProps}
    />
    <Composition
      id="DocumentaryLong"
      component={DocumentaryVideo}
      durationInFrames={1800}
      fps={30}
      width={1920}
      height={1080}
      defaultProps={{...smokeProps, format: 'long'}}
    />
  </>
);
