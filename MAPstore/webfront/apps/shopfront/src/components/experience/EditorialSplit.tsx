import { Link } from "react-router-dom";
import { Img } from "@/components/ui";
import { cn } from "@/lib/cn";

/** Asymmetric editorial story block (big image + serif headline + CTA). */
export function EditorialSplit({
  eyebrow,
  title,
  body,
  cta,
  to,
  image,
  video,
  reverse,
}: {
  eyebrow: string;
  title: string;
  body: string;
  cta: string;
  to: string;
  image?: string;
  video?: string;
  reverse?: boolean;
}) {
  return (
    <section className="py-14">
      <div className="mx-auto grid max-w-[1200px] items-center gap-8 px-4 md:grid-cols-2">
        <div className={cn("relative aspect-[4/5] overflow-hidden rounded-3xl bg-cobalt-50", reverse && "md:order-2")}>
          {video ? (
            <video
              className="h-full w-full object-cover"
              src={video}
              autoPlay
              muted
              loop
              playsInline
              poster={image}
              onError={(e) => {
                (e.currentTarget as HTMLVideoElement).style.display = "none";
              }}
            />
          ) : (
            <Img src={image} alt={title} className="h-full w-full" />
          )}
        </div>
        <div className={cn(reverse && "md:order-1")}>
          <p className="text-xs font-semibold uppercase tracking-[0.22em] text-cobalt-500">{eyebrow}</p>
          <h2 className="mt-3 font-serif text-3xl font-semibold text-ink sm:text-4xl">{title}</h2>
          <p className="mt-4 max-w-md leading-relaxed text-ink-dim">{body}</p>
          <Link to={to} className="btn-primary mt-6 inline-flex">
            {cta}
          </Link>
        </div>
      </div>
    </section>
  );
}
