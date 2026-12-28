import type { AnchorHTMLAttributes, Ref } from 'react';

type Props = AnchorHTMLAttributes<HTMLAnchorElement> & {
  ref?: Ref<HTMLAnchorElement>;
  prefetch?: unknown;
  replace?: unknown;
  scroll?: unknown;
};

/** `next/link` for a plain page: an ordinary link. */
export default function Link(props: Props) {
  const rest = { ...props };
  delete rest.prefetch;
  delete rest.replace;
  delete rest.scroll;
  return <a {...rest} />;
}
