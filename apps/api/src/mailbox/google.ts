// Google's side of connecting a mailbox (SPEC-28, ADR-0045): the OAuth authorisation code flow
// for web servers, with PKCE, and the authorised clients built from a stored refresh token.
// Behind an interface so tests use a fake; nothing here logs a token, a code or a verifier.
//
// Endpoints (Google's OAuth 2.0 for web server applications): authorisation at
// accounts.google.com/o/oauth2/v2/auth, token exchange and refresh at oauth2.googleapis.com/token,
// revocation at oauth2.googleapis.com/revoke.
import {
  CodeChallengeMethod,
  OAuth2Client,
  UserRefreshClient,
  type AuthClient,
} from "google-auth-library";

export const SCOPE_OPENID = "openid";
export const SCOPE_EMAIL = "email";
export const SCOPE_GMAIL_READONLY = "https://www.googleapis.com/auth/gmail.readonly";
export const SCOPE_GMAIL_SEND = "https://www.googleapis.com/auth/gmail.send";
export const MAILBOX_SCOPES = [
  SCOPE_OPENID,
  SCOPE_EMAIL,
  SCOPE_GMAIL_READONLY,
  SCOPE_GMAIL_SEND,
] as const;

export interface AuthorizationRequest {
  state: string;
  codeChallenge: string;
  loginHint?: string;
}

export interface GrantedTokens {
  /** Absent when Google did not issue one (it should, with `prompt=consent`). */
  refreshToken: string | null;
  /** The scopes Google actually granted; the person may untick some (granular consent). */
  scopes: string[];
}

export interface MailboxOAuth {
  /** A fresh PKCE pair: the verifier stays on the server, the challenge goes to Google. */
  pkce(): Promise<{ verifier: string; challenge: string }>;
  authorizeUrl(request: AuthorizationRequest): string;
  exchange(code: string, verifier: string): Promise<GrantedTokens>;
  /** An authorised client for Gmail calls, refreshing its access token from the refresh token. */
  client(refreshToken: string): AuthClient;
  revoke(refreshToken: string): Promise<void>;
}

export interface GoogleOAuthSettings {
  clientId: string;
  clientSecret: string;
  redirectUri: string;
}

export class GoogleMailboxOAuth implements MailboxOAuth {
  readonly #oauth: OAuth2Client;

  constructor(private readonly settings: GoogleOAuthSettings) {
    this.#oauth = new OAuth2Client({
      clientId: settings.clientId,
      clientSecret: settings.clientSecret,
      redirectUri: settings.redirectUri,
    });
  }

  async pkce(): Promise<{ verifier: string; challenge: string }> {
    const { codeVerifier, codeChallenge } = await this.#oauth.generateCodeVerifierAsync();
    if (!codeChallenge) throw new Error("no PKCE challenge was generated");
    return { verifier: codeVerifier, challenge: codeChallenge };
  }

  authorizeUrl(request: AuthorizationRequest): string {
    return this.#oauth.generateAuthUrl({
      access_type: "offline",
      // Always show consent, so Google returns a refresh token on every connect.
      prompt: "consent",
      include_granted_scopes: false,
      scope: [...MAILBOX_SCOPES],
      state: request.state,
      code_challenge: request.codeChallenge,
      code_challenge_method: CodeChallengeMethod.S256,
      ...(request.loginHint ? { login_hint: request.loginHint } : {}),
    });
  }

  async exchange(code: string, verifier: string): Promise<GrantedTokens> {
    const { tokens } = await this.#oauth.getToken({ code, codeVerifier: verifier });
    return {
      refreshToken: tokens.refresh_token ?? null,
      scopes: (tokens.scope ?? "").split(/\s+/).filter(Boolean),
    };
  }

  client(refreshToken: string): AuthClient {
    return new UserRefreshClient({
      clientId: this.settings.clientId,
      clientSecret: this.settings.clientSecret,
      refreshToken,
    });
  }

  async revoke(refreshToken: string): Promise<void> {
    await this.#oauth.revokeToken(refreshToken);
  }
}

/**
 * Google refused the stored sign-in: revoked, expired (7 days while the consent screen is in
 * "Testing", or unused for months), or the account changed. Only reconnecting helps.
 */
export function isInvalidGrant(error: unknown): boolean {
  const candidate = error as {
    message?: unknown;
    response?: { data?: { error?: unknown } };
  } | null;
  if (candidate?.response?.data?.error === "invalid_grant") return true;
  return typeof candidate?.message === "string" && /\binvalid_grant\b/.test(candidate.message);
}

/** Google's HTTP status on a failed call, if it had one. */
export function googleStatus(error: unknown): number | undefined {
  const candidate = error as { status?: unknown; response?: { status?: unknown } } | null;
  const status = candidate?.response?.status ?? candidate?.status;
  return typeof status === "number" ? status : undefined;
}
