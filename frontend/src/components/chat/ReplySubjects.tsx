'use client';

import { useState } from 'react';
import Link from 'next/link';
import CoverImage from '@/components/media/CoverImage';
import type { ReplySubject } from '@/stores/useChatStore';

export default function ReplySubjects({ subjects }: { subjects: ReplySubject[] }) {
  const [failedCovers, setFailedCovers] = useState<Record<number, string>>({});
  const hasCover = (subject: ReplySubject) => Boolean(subject.cover && failedCovers[subject.id] !== subject.cover);
  const withCover = subjects.filter(hasCover);
  const withoutCover = subjects.filter((subject) => !hasCover(subject));

  return (
    <section className="assistant-reply-subjects" aria-label="相关作品">
      {withCover.length > 0 && (
        <ul className="assistant-reply-subjects__posters">
          {withCover.map((subject) => (
            <li key={subject.id}>
              <Link className="assistant-reply-subjects__poster" href={`/subjects/${subject.id}`}>
                <span className="assistant-reply-subjects__cover">
                  <CoverImage
                    src={subject.cover}
                    alt=""
                    fill
                    sizes="110px"
                    retryCount={0}
                    onFinalError={() => {
                      const cover = subject.cover;
                      if (cover) setFailedCovers((failed) => ({ ...failed, [subject.id]: cover }));
                    }}
                  />
                </span>
                <span>{subject.title}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      {withoutCover.length > 0 && (
        <ul className="assistant-reply-subjects__links" aria-label="暂无封面的作品">
          {withoutCover.map((subject) => (
            <li key={subject.id}>
              <Link href={`/subjects/${subject.id}`}>{subject.title}</Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
