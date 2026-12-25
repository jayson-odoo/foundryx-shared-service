/** `next/navigation` for a plain page: an ordinary page load. */
const router = {
  push: (href: string) => window.location.assign(href),
  replace: (href: string) => window.location.replace(href),
  back: () => window.history.back(),
  refresh: () => window.location.reload(),
  prefetch: () => {},
};

export const useRouter = () => router;
export const usePathname = () => window.location.pathname;
export const useSearchParams = () => new URLSearchParams(window.location.search);
