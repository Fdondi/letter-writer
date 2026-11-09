import React, { useState, useEffect, useRef } from "react";
import { Outlet, useNavigate, useLocation, useSearchParams } from "react-router-dom";
import StyleInstructionsBlade from "../components/StyleInstructionsBlade";
import OverlayPanel from "../components/OverlayPanel";
import PersonalDataPage from "../components/PersonalDataPage";
import DocumentsPage from "../components/DocumentsPage";
import SettingsPage from "../components/SettingsPage";
import SessionBackupsPage from "../components/SessionBackupsPage";
import CostsPage from "../components/CostsPage";
import AuthButton from "../components/AuthButton";
import AppVersionLabel from "../components/AppVersionLabel";
import HarnessBanner from "../components/HarnessBanner";
import CostDisplay from "../components/CostDisplay";
import LocalPricingWarningModal from "../components/LocalPricingWarningModal.jsx";
import SessionExpiredModal from "../components/SessionExpiredModal.jsx";
import { initializeCsrfToken } from "../utils/apiHelpers";
import { COST_TRACKING_ERROR_EVENT } from "../utils/costTracking";
import { scheduleGoogleOAuthRedirect } from "../utils/googleOAuthRedirect";
import { showNotification } from "../utils/apiNotifications";
import { useJobSession } from "../contexts/JobSessionContext";
import { getScaleConfig } from "../utils/competenceScales";
import { harnessRestorePath, loadHarnessFixture } from "../utils/harnessFixtureBoot";
import { LIVE, LIVE_HOME, isLeavingForSwitch, modeOfSlot } from "../utils/workMode";

export default function AppLayout() {
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const session = useJobSession();
  const fillViewport =
    location.pathname.startsWith("/flows/vendors") ||
    location.pathname.startsWith("/flows/agentic") ||
    location.pathname.startsWith("/flows/paragraph");
  const { isAuthenticated, checkingAuth, showSessionExpiredModal } = session;
  const harnessFixtureBootRef = useRef(false);

  // Overlay flags (layout-local, dies with AppLayout)
  const [showStyleBlade, setShowStyleBlade] = useState(false);
  const [instructionsUpstreamPending, setInstructionsUpstreamPending] = useState(false);
  const [showCvOverlay, setShowCvOverlay] = useState(false);
  const [showDocumentsOverlay, setShowDocumentsOverlay] = useState(false);
  const [showSettingsOverlay, setShowSettingsOverlay] = useState(false);
  const [showRestoreOverlay, setShowRestoreOverlay] = useState(false);
  const [showCostsOverlay, setShowCostsOverlay] = useState(false);
  const [costTrackingError, setCostTrackingError] = useState(null);

  // CSRF + cost tracking on mount
  useEffect(() => {
    initializeCsrfToken().catch((e) => console.warn("CSRF init:", e));
    const onCostErr = (event) => {
      const message = event?.detail?.message;
      if (message) setCostTrackingError(message);
    };
    window.addEventListener(COST_TRACKING_ERROR_EVENT, onCostErr);
    return () => window.removeEventListener(COST_TRACKING_ERROR_EVENT, onCostErr);
  }, []);

  const applyBackupRestore = session.applyBackupRestore;
  const fixtureId = searchParams.get("fixture");

  useEffect(() => {
    if (!isAuthenticated) return undefined;
    if (!fixtureId || harnessFixtureBootRef.current) return undefined;
    harnessFixtureBootRef.current = true;
    let cancelled = false;
    (async () => {
      try {
        const payload = await loadHarnessFixture(fixtureId);
        if (cancelled) return;
        const result = applyBackupRestore(payload.session_state || {}, payload.session_id || null);
        setSearchParams({}, { replace: true });
        const path = harnessRestorePath(result);
        navigate(path === "/" ? LIVE_HOME : path, { replace: true, state: path === "/" ? {} : { rehydrated: true } });
      } catch (e) {
        console.warn("Harness fixture load failed:", e);
        harnessFixtureBootRef.current = false;
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [isAuthenticated, fixtureId, applyBackupRestore, setSearchParams, navigate]);

  // Warn on unload when unsaved work exists
  useEffect(() => {
    if (isAuthenticated !== true) return undefined;
    const hasUnsaved = session.hasUnsavedComposeInput;
    if (!hasUnsaved) return undefined;
    const handler = (e) => {
      // A live/batch switch saved the work on the server before reloading.
      if (isLeavingForSwitch()) return;
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [isAuthenticated, session.hasUnsavedComposeInput]);

  if (checkingAuth) {
    return (
      <div style={{ display: "flex", flexDirection: "column", minHeight: "100vh", backgroundColor: "var(--bg-color)", color: "var(--text-color)" }}>
        <div style={{ padding: "12px 20px", display: "flex", alignItems: "baseline", gap: 8, flexWrap: "wrap" }}>
          <h1 style={{ margin: 0, fontSize: "24px", fontWeight: 600, color: "var(--text-color)" }}>Letter Writer</h1>
          <AppVersionLabel />
        </div>
        <div style={{ flex: 1, display: "flex", justifyContent: "center", alignItems: "center" }}>
          <div>Checking authentication...</div>
        </div>
      </div>
    );
  }

  if (!isAuthenticated) {
    return (
      <div style={{ display: "flex", justifyContent: "center", alignItems: "center", minHeight: "100vh", backgroundColor: "var(--bg-color)", color: "var(--text-color)", padding: "20px" }}>
        <div style={{ maxWidth: "400px", width: "100%", padding: "40px", backgroundColor: "var(--panel-bg)", border: "1px solid var(--border-color)", borderRadius: "8px", boxShadow: "0 4px 12px rgba(0,0,0,0.1)", textAlign: "center" }}>
          <div style={{ display: "flex", alignItems: "baseline", justifyContent: "center", gap: 8, flexWrap: "wrap", marginBottom: "10px" }}>
            <h1 style={{ margin: 0, fontSize: "24px", fontWeight: 600 }}>Letter Writer</h1>
            <AppVersionLabel />
          </div>
          <p style={{ marginBottom: "30px", color: "var(--text-color)", opacity: 0.8 }}>Sign in to continue</p>
          <button
            onClick={() => scheduleGoogleOAuthRedirect()}
            style={{ width: "100%", padding: "12px 24px", fontSize: "16px", fontWeight: 600, backgroundColor: "#4285f4", color: "white", border: "none", borderRadius: "4px", cursor: "pointer" }}
          >
            Sign in with Google
          </button>
        </div>
      </div>
    );
  }

  return (
    <div
      style={{
        padding: 20,
        backgroundColor: "var(--bg-color)",
        color: "var(--text-color)",
        boxSizing: "border-box",
        display: "flex",
        flexDirection: "column",
        ...(fillViewport
          ? { height: "100dvh", maxHeight: "100dvh", overflow: "hidden" }
          : { minHeight: "100vh" }),
      }}
    >
      {costTrackingError && (
        <div role="alert" style={{ marginBottom: 12, padding: "10px 14px", backgroundColor: "var(--error-bg, #fef2f2)", border: "1px solid var(--error-border, #fecaca)", borderRadius: 6, color: "var(--error-text, #b91c1c)", fontSize: 13, display: "flex", justifyContent: "space-between", gap: 12, alignItems: "flex-start", flexShrink: 0 }}>
          <span><strong>Cost tracking unavailable:</strong> {costTrackingError}</span>
          <button type="button" onClick={() => setCostTrackingError(null)} style={{ flexShrink: 0, border: "none", background: "transparent", color: "inherit", cursor: "pointer", fontSize: 16, lineHeight: 1 }} aria-label="Dismiss cost tracking warning">×</button>
        </div>
      )}
      <HarnessBanner />

      <div style={{ position: "relative", marginBottom: 12, flexShrink: 0 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <div style={{ display: "flex", alignItems: "baseline", gap: 8, flexWrap: "wrap", minWidth: 0 }}>
            <h1 style={{ margin: 0, color: "var(--text-color)" }}>Letter Writer</h1>
            <AppVersionLabel />
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <button onClick={() => navigate("/")} style={{ padding: "8px 12px", border: "1px solid var(--border-color)", borderRadius: "4px", backgroundColor: location.pathname === "/" ? "#3b82f6" : "var(--button-bg)", color: location.pathname === "/" ? "white" : "var(--button-text)", cursor: "pointer", fontSize: "14px" }}>Home</button>
            <button onClick={() => setShowStyleBlade(true)} style={{ padding: "8px 12px", border: "1px solid var(--border-color)", borderRadius: "4px", backgroundColor: "var(--button-bg)", color: "var(--button-text)", cursor: "pointer", fontSize: "14px", position: "relative" }}>
              AI Instructions
              {instructionsUpstreamPending && (
                <span title="Default instructions updated" style={{ position: "absolute", top: 4, right: 4, width: 8, height: 8, borderRadius: "50%", backgroundColor: "#6366f1" }} />
              )}
            </button>
            <button onClick={() => setShowCvOverlay(true)} style={{ padding: "8px 12px", border: "1px solid var(--border-color)", borderRadius: "4px", backgroundColor: showCvOverlay ? "#3b82f6" : "var(--button-bg)", color: showCvOverlay ? "white" : "var(--button-text)", cursor: "pointer", fontSize: "14px" }}>Your CV</button>
            <button onClick={() => setShowDocumentsOverlay(true)} style={{ padding: "8px 12px", border: "1px solid var(--border-color)", borderRadius: "4px", backgroundColor: showDocumentsOverlay ? "#3b82f6" : "var(--button-bg)", color: showDocumentsOverlay ? "white" : "var(--button-text)", cursor: "pointer", fontSize: "14px" }}>Previous Examples</button>
            {/* A restore replaces the session's letter: only on the new-letter route. */}
            {modeOfSlot(session.workSlot) === LIVE && location.pathname !== "/" && <button onClick={() => setShowRestoreOverlay(true)} style={{ padding: "8px 12px", border: "1px solid var(--border-color)", borderRadius: "4px", backgroundColor: showRestoreOverlay ? "#3b82f6" : "var(--button-bg)", color: showRestoreOverlay ? "white" : "var(--button-text)", cursor: "pointer", fontSize: "14px" }}>Restore</button>}
            <button onClick={() => setShowSettingsOverlay(true)} style={{ padding: "8px 12px", border: "1px solid var(--border-color)", borderRadius: "4px", backgroundColor: showSettingsOverlay ? "#3b82f6" : "var(--button-bg)", color: showSettingsOverlay ? "white" : "var(--button-text)", cursor: "pointer", fontSize: "14px" }}>Settings</button>
            <CostDisplay onNavigate={() => setShowCostsOverlay(true)} />
            <AuthButton />
          </div>
        </div>
      </div>

      <div style={{ flex: 1, display: "flex", flexDirection: "column", minHeight: 0, overflow: "hidden" }}><Outlet /></div>

      <OverlayPanel title="Your CV" isOpen={showCvOverlay} onClose={() => setShowCvOverlay(false)}><PersonalDataPage /></OverlayPanel>
      <OverlayPanel title="Previous Examples" isOpen={showDocumentsOverlay} onClose={() => setShowDocumentsOverlay(false)}><DocumentsPage /></OverlayPanel>
      <OverlayPanel title="Settings" isOpen={showSettingsOverlay} onClose={() => setShowSettingsOverlay(false)}>
        <SettingsPage
          vendors={session.vendors}
          selectedVendors={session.selectedVendors}
          setSelectedVendors={session.setSelectedVendors}
          setBackgroundModels={session.setBackgroundModels}
          onCompetenceScalesChange={() => session.setCompetenceScaleConfig(getScaleConfig())}
          guardBeforeEnablingLocal={session.guardBeforeEnablingLocal}
        />
      </OverlayPanel>
      <OverlayPanel title="Restore" isOpen={showRestoreOverlay} onClose={() => setShowRestoreOverlay(false)}>
        <SessionBackupsPage
          onSessionRestored={(sessionState, sessionId) => {
            const result = session.applyBackupRestore(sessionState, sessionId);
            if (result.vendor) {
              navigate("/flows/vendors", { state: { rehydrated: true } });
            } else if (result.agentic) {
              navigate("/flows/agentic", { state: { rehydrated: true } });
            } else if (result.paragraph) {
              navigate("/flows/paragraph", { state: { rehydrated: true } });
            } else if (result.restored) {
              navigate(LIVE_HOME, { replace: true });
            }
            if (result.restored) {
              showNotification("Session restored from host backup");
              setShowRestoreOverlay(false);
            }
          }}
        />
      </OverlayPanel>
      <OverlayPanel title="API Costs" isOpen={showCostsOverlay} onClose={() => setShowCostsOverlay(false)}><CostsPage /></OverlayPanel>

      <LocalPricingWarningModal
        isOpen={session.localPricingModalOpen}
        onContinue={session.handleLocalPricingModalContinue}
        onCancel={session.handleLocalPricingModalCancel}
        dismissChecked={session.localPricingDismissChecked}
        onDismissCheckedChange={session.setLocalPricingDismissChecked}
      />

      <SessionExpiredModal isOpen={showSessionExpiredModal} />

      <StyleInstructionsBlade
        isOpen={showStyleBlade}
        onClose={() => setShowStyleBlade(false)}
        onUpstreamStatusChange={setInstructionsUpstreamPending}
      />
    </div>
  );
}
