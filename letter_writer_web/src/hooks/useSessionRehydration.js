import { useEffect, useRef } from "react";
import { useNavigate, useLocation } from "react-router-dom";
import { applyRestoredSessionState } from "../utils/applySessionRestore";
import { showNotification } from "../utils/apiNotifications";
import { LIVE_HOME, consumeModeSwitch } from "../utils/workMode";

/**
 * On browser reload/back-forward, recover session from server when the intake form is still pristine.
 */
export function useSessionRehydration({
  checkingAuth,
  isAuthenticated,
  isFormSnapshotPristine,
  latestFormSnapshotRef,
  sessionSetters,
  setPendingVendorRestore,
  setPendingAgenticRestore,
  setPendingParagraphRestore,
}) {
  const navigate = useNavigate();
  const location = useLocation();
  const rehydrationAttemptedRef = useRef(false);

  useEffect(() => {
    if (rehydrationAttemptedRef.current) return;
    if (checkingAuth || !isAuthenticated) return;

    // Set when the page was reloaded to enter the live or batch route (utils/workMode.js).
    const switchInfo = consumeModeSwitch();
    const navEntry = performance.getEntriesByType("navigation")?.[0];
    const navType = navEntry?.type || "navigate";
    const isReloadLikeNav = navType === "reload" || navType === "back_forward";
    if (!isReloadLikeNav && !switchInfo) {
      rehydrationAttemptedRef.current = true;
      return;
    }

    if (!isFormSnapshotPristine(latestFormSnapshotRef.current)) {
      rehydrationAttemptedRef.current = true;
      return;
    }

    rehydrationAttemptedRef.current = true;
    let cancelled = false;
    const onAgenticRoute = location.pathname.startsWith("/flows/agentic");
    // The home page and the job lists keep their page; the letter routes go back into the flow.
    const mayEnterFlow =
      Boolean(switchInfo?.openLetter) || location.pathname === LIVE_HOME || location.pathname.startsWith("/flows/");
    const goToFlow = (path) => {
      if (mayEnterFlow && !location.pathname.startsWith(path)) {
        navigate(path, { replace: true, state: { rehydrated: true } });
      }
    };

    (async () => {
      try {
        const [sessionRes, agenticRes] = await Promise.all([
          fetch("/api/phases/state/", { credentials: "include" }),
          onAgenticRoute
            ? fetch("/api/phases/agentic/state/", { credentials: "include" })
            : Promise.resolve(null),
        ]);
        if (cancelled || !sessionRes.ok) return;

        const sessionPayload = await sessionRes.json();
        if (cancelled) return;

        if (!isFormSnapshotPristine(latestFormSnapshotRef.current)) return;

        const sessionId = sessionPayload?.session_id;
        const state = { ...(sessionPayload?.session_state || {}) };

        if (onAgenticRoute && agenticRes && agenticRes.ok) {
          const agenticPayload = await agenticRes.json();
          if (cancelled) return;
          if (agenticPayload?.agentic_state) {
            state.agentic = agenticPayload.agentic_state;
          }
        }

        const result = applyRestoredSessionState(state, sessionSetters, {
          sessionId,
          forceAssembly: Boolean(switchInfo?.forceAssembly),
        });
        if (!result.restored) return;

        if (result.vendor) {
          setPendingVendorRestore(result.vendor);
          goToFlow("/flows/vendors");
        }

        if (result.agentic) {
          setPendingAgenticRestore(result.agentic);
          goToFlow("/flows/agentic");
        }

        if (result.paragraph) {
          setPendingParagraphRestore?.(result.paragraph);
          goToFlow("/flows/paragraph");
        }

        // Only job details: a flow page has nothing to show, the intake does.
        if (!result.vendor && !result.agentic && !result.paragraph && location.pathname.startsWith("/flows/")) {
          navigate(LIVE_HOME, { replace: true });
        }

        if (!switchInfo) {
          showNotification("Recovered previous session after browser reload");
        } else if (switchInfo.notice) {
          showNotification(switchInfo.notice);
        }
      } catch (e) {
        console.warn("Reload rehydration skipped:", e);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [
    checkingAuth,
    isAuthenticated,
    isFormSnapshotPristine,
    latestFormSnapshotRef,
    sessionSetters,
    setPendingVendorRestore,
    setPendingAgenticRestore,
    setPendingParagraphRestore,
    navigate,
    location.pathname,
  ]);
}
