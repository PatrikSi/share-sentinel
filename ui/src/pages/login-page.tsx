import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";

import { StatusBanner } from "@/components/status-banner";
import { responseErrorMessage } from "@/lib/api";
import { markSessionAuthenticated, resetSession, SessionUser, useSession } from "@/lib/auth";
import { boundedFetch } from "@/lib/bounded-fetch";
import { API_BASE } from "@/lib/runtime-config";

type RegistrationSettings = {
  allow_self_registration: boolean;
  password_min_length: number;
  password_require_lowercase: boolean;
  password_require_uppercase: boolean;
  password_require_number: boolean;
  password_require_special: boolean;
  sso_enabled: boolean;
  sso_display_name?: string | null;
};

function resolveNextPath(raw: string | null): string {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//") || raw.includes("\\") || /[\u0000-\u001f\u007f]/.test(raw)) {
    return "/projects";
  }
  return raw === "/" ? "/projects" : raw;
}

export function oidcErrorMessage(code: string | null): string | null {
  if (!code) return null;
  const messages: Record<string, string> = {
    account_unavailable: "Your account is not approved or has been disabled. Contact an administrator.",
    ambiguous_signing_key: "The identity provider did not identify one signing key. Contact an administrator.",
    browser_mismatch: "The sign-in response did not match this browser. Start sign-in again.",
    database_unavailable: "Sign-in could not be completed because the account service is temporarily unavailable. Try again shortly.",
    domain_not_allowed: "Your email domain is not allowed to use this deployment.",
    email_not_verified: "Your identity provider did not confirm a verified email address.",
    expired_state: "The sign-in request expired or was already used. Start sign-in again.",
    identity_conflict: "This local account is linked to a different identity. Contact an administrator.",
    identity_orphaned: "The linked local account is unavailable. Contact an administrator.",
    internal_error: "Sign-in could not be completed because of an internal error. Try again or contact an administrator.",
    invalid_authorized_party: "The identity provider returned a response for a different application. Contact an administrator.",
    invalid_code: "The identity provider did not return a usable authorization code. Start sign-in again.",
    invalid_email: "The identity provider returned an invalid email address. Contact an administrator.",
    invalid_id_token: "The identity provider response could not be verified. Contact an administrator if this continues.",
    invalid_jwks: "The identity provider published an invalid signing-key set. Contact an administrator.",
    invalid_nonce: "The sign-in response did not match the request. Start sign-in again.",
    invalid_signing_key: "The identity provider signing key is not valid for login verification. Contact an administrator.",
    invalid_state: "The sign-in request state was invalid. Start sign-in again.",
    invalid_subject: "The identity provider did not return a usable account identifier. Contact an administrator.",
    linking_disabled: "Automatic account linking is disabled. Contact an administrator.",
    missing_email: "The identity provider did not return the required email claim. Contact an administrator.",
    missing_id_token: "The identity provider did not return an identity token. Contact an administrator.",
    provider_error: "The identity provider returned an invalid response. Try again or contact an administrator.",
    provisioning_disabled: "No local account is linked to this identity. Contact an administrator for access.",
    provision_failed: "The local account could not be provisioned. Contact an administrator.",
    provider_denied: "The identity provider did not authorize sign-in.",
    provider_busy: "Single sign-on is at capacity while other provider requests finish. Wait a few seconds and try again.",
    provider_rejected: "The identity provider rejected the sign-in request. Try again or contact an administrator.",
    provider_response_too_large: "The identity provider returned an unexpectedly large response. Contact an administrator.",
    provider_unavailable: "The identity provider is temporarily unavailable. Try again shortly.",
    rate_limited: "Too many single sign-on attempts were started. Wait a minute and try again.",
    signing_key_unavailable: "The identity provider signing key is not available. Try again shortly or contact an administrator.",
    state_collision: "Single sign-on could not be initialized safely. Start sign-in again.",
    state_unavailable: "Single sign-on is temporarily unavailable because its state service could not be reached.",
    unsupported_id_token: "The identity provider used an unsupported signing method. Contact an administrator.",
  };
  return messages[code] || "Single sign-on could not be completed. Start sign-in again or contact an administrator.";
}

export function securityChangeMessage(code: string | null): string | null {
  if (code === "password_changed") return "Your password was updated and all sessions were revoked. Sign in with your new password to continue.";
  if (code === "sessions_revoked") return "All sessions were revoked, including this browser. Sign in again to continue.";
  return null;
}

export function LoginPage() {
  const session = useSession();
  const location = useLocation();
  const navigate = useNavigate();
  const next = new URLSearchParams(location.search).get("next");
  const oidcError = new URLSearchParams(location.search).get("oidc_error");
  const nextPath = resolveNextPath(next);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const submittingRef = useRef(false);
  const [registerMode, setRegisterMode] = useState(false);
  const [registrationSettings, setRegistrationSettings] = useState<RegistrationSettings | null>(null);
  const [registrationWarning, setRegistrationWarning] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(() => oidcErrorMessage(oidcError));
  const [info, setInfo] = useState<string | null>(() => securityChangeMessage(session.securityChange || null));

  useEffect(() => {
    if (session.status === "anonymous" && session.securityChange) setInfo(securityChangeMessage(session.securityChange));
  }, [session.securityChange, session.status]);

  useEffect(() => {
    const controller = new AbortController();
    boundedFetch(`${API_BASE}/auth/registration-settings`, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) {
          setRegistrationWarning(await responseErrorMessage(response));
          return;
        }
        const data = await response.json();
        setRegistrationSettings(data as RegistrationSettings);
        setRegistrationWarning(null);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") return;
        setRegistrationSettings(null);
        setRegistrationWarning(
          err instanceof Error ? `${err.message} Sign-in is still available.` : "Registration options could not be loaded. Sign-in is still available.",
        );
      });
    return () => controller.abort();
  }, []);

  const allowRegistration = !!registrationSettings?.allow_self_registration;
  const ssoEnabled = !!registrationSettings?.sso_enabled;
  const passwordHints = useMemo(() => {
    if (!registrationSettings) return [];
    const hints = [`Minimum length ${registrationSettings.password_min_length}`];
    if (registrationSettings.password_require_lowercase) hints.push("Lowercase letter");
    if (registrationSettings.password_require_uppercase) hints.push("Uppercase letter");
    if (registrationSettings.password_require_number) hints.push("Number");
    if (registrationSettings.password_require_special) hints.push("Special character");
    return hints;
  }, [registrationSettings]);

  if (session.status === "authenticated") {
    return <Navigate to={nextPath} replace />;
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submittingRef.current) return;
    submittingRef.current = true;
    setLoading(true);
    setError(null);
    setInfo(null);

    try {
      if (registerMode) {
        if (password !== confirmPassword) {
          throw new Error("Passwords do not match.");
        }
        const response = await boundedFetch(`${API_BASE}/auth/register`, {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email, password }),
        });
        if (!response.ok) {
          throw new Error(await responseErrorMessage(response));
        }
        setInfo("Registration submitted. A system administrator must approve the account before sign-in.");
        setRegisterMode(false);
        setPassword("");
        setConfirmPassword("");
      } else {
        const response = await boundedFetch(`${API_BASE}/auth/login`, {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email, password }),
        });
        if (!response.ok) {
          throw new Error(await responseErrorMessage(response));
        }
        const data = await response.json();
        const user = data.user as SessionUser;
        markSessionAuthenticated(user);
        try { localStorage.setItem("share_sentinel_theme", user.ui_theme); } catch { /* Browser storage is optional. */ }
        navigate(nextPath, { replace: true });
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      submittingRef.current = false;
      setLoading(false);
    }
  }

  return (
    <section className="mx-auto mt-16 max-w-md">
      <div className="panel rounded-lg p-6 shadow-sm">
        <p className="mb-1 text-xs font-semibold uppercase tracking-wider text-emerald-700 dark:text-emerald-300">Share Sentinel</p>
        <h1 className="text-2xl font-semibold tracking-tight">{registerMode ? "Create account" : "Sign in"}</h1>

        {allowRegistration ? (
          <button
            className="mt-3 text-xs font-semibold uppercase tracking-[0.18em] text-emerald-700 underline underline-offset-4 dark:text-emerald-300"
            type="button"
            disabled={loading}
            onClick={() => {
              setRegisterMode((current) => !current);
              setError(null);
              setInfo(null);
            }}
          >
            {registerMode ? "Back to sign in" : "Request access"}
          </button>
        ) : null}

        <div className="mt-5 space-y-3">
          {session.status === "error" ? (
            <StatusBanner tone="error" title="Session Check Unavailable">
              <p>{session.error || "The authentication service could not be reached."} Your login state has not been changed.</p>
              <button className="mt-2 rounded border border-current px-2 py-1 text-xs font-semibold" onClick={resetSession} type="button">
                Retry session check
              </button>
            </StatusBanner>
          ) : null}
          {error ? (
            <StatusBanner tone="error" title="Request Failed">
              <p>{error}</p>
            </StatusBanner>
          ) : null}
          {info ? (
            <StatusBanner tone="success" title="Request Accepted">
              <p>{info}</p>
            </StatusBanner>
          ) : null}
          {registrationWarning ? (
            <StatusBanner tone="warning" title="Registration Settings Unavailable">
              <p>{registrationWarning}</p>
            </StatusBanner>
          ) : null}
          {registerMode ? (
            <StatusBanner tone="info" title="Password Policy">
              <div className="flex flex-wrap gap-2 text-xs">
                {passwordHints.length > 0 ? passwordHints.map((hint) => <span className="rounded-full bg-white/70 px-3 py-1 dark:bg-slate-950/40" key={hint}>{hint}</span>) : <span>Must satisfy the current server password policy.</span>}
              </div>
            </StatusBanner>
          ) : null}
        </div>

        <form className="mt-5 space-y-4" onSubmit={onSubmit}>
          <label className="block text-sm">
            Email
            <input
              className="mt-1 w-full rounded-md border border-slate-300 bg-white px-3 py-2.5 text-slate-900 placeholder:text-slate-400 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100 dark:placeholder:text-slate-500"
              type="email"
              autoComplete="username"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              placeholder="analyst@example.com"
              required
            />
          </label>
          <label className="block text-sm">
            {registerMode ? "Create password" : "Password"}
            <input
              className="mt-1 w-full rounded-md border border-slate-300 bg-white px-3 py-2.5 text-slate-900 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
              type="password"
              autoComplete={registerMode ? "new-password" : "current-password"}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              required
            />
          </label>
          {registerMode ? (
            <label className="block text-sm">
              Confirm password
              <input
                className="mt-1 w-full rounded-md border border-slate-300 bg-white px-3 py-2.5 text-slate-900 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
                type="password"
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(event) => setConfirmPassword(event.target.value)}
                required
              />
            </label>
          ) : null}
          <button
            className="w-full rounded-md bg-emerald-700 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-emerald-600 disabled:opacity-50"
            disabled={loading || (registerMode && !allowRegistration)}
            type="submit"
          >
            {loading ? (registerMode ? "Submitting account request..." : "Signing in...") : registerMode ? "Submit account request" : "Sign in"}
          </button>
        </form>

        {!registerMode && ssoEnabled ? (
          <div className="mt-5 border-t border-slate-200 pt-5 dark:border-slate-800">
            <button
              className="w-full rounded-md border border-slate-300 bg-white px-4 py-2.5 text-sm font-semibold text-slate-900 transition hover:border-emerald-600 hover:text-emerald-800 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100 dark:hover:border-emerald-500 dark:hover:text-emerald-300"
              disabled={loading}
              onClick={() => {
                setError(null);
                window.location.assign(`${API_BASE}/auth/oidc/start?next=${encodeURIComponent(nextPath)}`);
              }}
              type="button"
            >
              Continue with {registrationSettings?.sso_display_name || "single sign-on"}
            </button>
            <p className="mt-2 text-center text-xs text-slate-500 dark:text-slate-400">
              You will return here after your identity provider verifies your account.
            </p>
          </div>
        ) : null}
      </div>
    </section>
  );
}
