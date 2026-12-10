import Link from "next/link";

type Props = {
  section: string;
  href: string;
  width: string; // the page's max-width class, so the header lines up with its content
};

/** Header for the inner pages (Help Center, Status): logo back to home, then the section name. */
export function SiteHeader({ section, href, width }: Props) {
  return (
    <header className="glass sticky top-0 z-40 border-b border-line/60">
      <nav className={`mx-auto flex ${width} items-center gap-2 px-4 py-3 text-sm sm:px-6`}>
        <Link href="/" className="flex items-center gap-2">
          <span className="bg-gradient-accent flex size-8 items-center justify-center rounded-lg text-sm font-bold text-white">S</span>
          <span className="font-semibold">Support Agent</span>
        </Link>
        <span className="text-muted">/</span>
        <Link href={href} className="text-muted hover:text-fg">
          {section}
        </Link>
        <Link href="/" className="ml-auto rounded-lg px-2.5 py-1.5 text-muted transition hover:bg-surface-2 hover:text-fg">
          Home
        </Link>
      </nav>
    </header>
  );
}
