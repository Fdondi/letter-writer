import React from "react";
import { Routes, Route, Navigate } from "react-router-dom";
import { JobSessionProvider } from "./contexts/JobSessionContext.jsx";
import AppLayout from "./layouts/AppLayout.jsx";
import HomePage from "./pages/HomePage.jsx";
import IntakePage from "./pages/IntakePage.jsx";
import VendorFlowPage from "./pages/VendorFlowPage.jsx";
import AgenticFlowPage from "./pages/AgenticFlowPage.jsx";
import AutocompleteFlowPage from "./pages/AutocompleteFlowPage.jsx";
import ParagraphFlowPage from "./pages/ParagraphFlowPage.jsx";
import JobsPage, { LegacyJobsRedirect } from "./pages/JobsPage.jsx";
import ModeGate from "./components/ModeGate.jsx";
import { BATCH, LIVE } from "./utils/workMode";

/**
 * `/` chooses between the two routes: a new letter (`/write`, live) or the desktop pipeline's jobs
 * (`/jobs/:stage`, batch). Letters of either route open in `/flows/*`.
 */
export default function AppRoutes() {
  return (
    <Routes>
      <Route
        element={
          <JobSessionProvider>
            <AppLayout />
          </JobSessionProvider>
        }
      >
        <Route path="/" element={<HomePage />} />
        <Route path="/write" element={<ModeGate mode={LIVE}><IntakePage /></ModeGate>} />
        <Route path="/jobs" element={<ModeGate mode={BATCH}><JobsPage /></ModeGate>} />
        <Route path="/jobs/:stage" element={<ModeGate mode={BATCH}><JobsPage /></ModeGate>} />
        <Route path="/opportunities" element={<LegacyJobsRedirect />} />
        <Route path="/flows/vendors" element={<VendorFlowPage />} />
        <Route path="/flows/agentic" element={<AgenticFlowPage />} />
        <Route path="/flows/autocomplete" element={<AutocompleteFlowPage />} />
        <Route path="/flows/paragraph" element={<ParagraphFlowPage />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
