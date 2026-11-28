import type { Metadata } from "next";

import { SignoffView } from "./signoff-view";

// A client's HR opens this from the sign-off email (SPEC-18 commit 5, R18-6). There is no account:
// the signed, single-use, expiring token in the link is the credential, and the API checks it.
export const metadata: Metadata = { title: "Sign-off", referrer: "no-referrer" };

export default async function SignoffPage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  return (
    <main className="flex min-h-dvh justify-center bg-muted/40 px-4 py-10">
      <div className="w-full max-w-2xl">
        <SignoffView token={token} />
      </div>
    </main>
  );
}
