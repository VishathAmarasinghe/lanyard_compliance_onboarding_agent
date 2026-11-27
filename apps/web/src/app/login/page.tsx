import type { Metadata } from "next";
import { redirect } from "next/navigation";

import { safeNext } from "@/lib/access";
import { getCurrentUser } from "@/lib/server/session";

import { LoginForm } from "./login-form";

export const metadata: Metadata = { title: "Sign in" };

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ next?: string }>;
}) {
  const { next } = await searchParams;
  if (await getCurrentUser()) redirect(safeNext(next));
  return (
    <main className="flex min-h-dvh items-center justify-center bg-muted/40 px-4">
      <div className="w-full max-w-sm rounded-xl border bg-background p-8 shadow-sm">
        <h1 className="text-xl font-semibold tracking-tight">Sign in to Lanyard</h1>
        <p className="mt-1 mb-6 text-sm text-muted-foreground">
          TalentBridge onboarding compliance
        </p>
        <LoginForm next={safeNext(next)} />
      </div>
    </main>
  );
}
