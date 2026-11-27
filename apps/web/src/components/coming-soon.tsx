export function ComingSoon({
  title,
  spec,
  children,
}: {
  title: string;
  spec: string;
  children?: React.ReactNode;
}) {
  return (
    <section className="max-w-2xl">
      <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
      <p className="mt-2 text-sm text-muted-foreground">
        {children ?? "This screen arrives"} in {spec}.
      </p>
    </section>
  );
}
