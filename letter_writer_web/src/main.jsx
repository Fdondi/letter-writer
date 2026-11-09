import React from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { DndProvider } from "react-dnd";
import { HTML5Backend } from "react-dnd-html5-backend";
import { LanguageProvider } from "./contexts/LanguageContext.jsx";
import AppRoutes from "./AppRoutes.jsx";
import { setupApiNotifications } from "./utils/apiNotifications";
import "./critical-theme.css";

// Vite base URL for runtime-only static assets (e.g. public/app-version.txt). Set before render; not part of the bundle graph.
if (typeof document !== "undefined") {
  document.documentElement.dataset.viteBaseUrl = import.meta.env.BASE_URL;
}

// Install global fetch wrapper for API completion notifications.
setupApiNotifications();

// Installable on the desktop (public/manifest.webmanifest). Production builds only.
if (import.meta.env.PROD && typeof navigator !== "undefined" && "serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register(`${import.meta.env.BASE_URL}sw.js`).catch((e) => console.warn("Service worker:", e));
  });
}

// NOTE: StrictMode is intentionally NOT enabled to avoid double-rendering in development
// which causes duplicate API calls and 202 heartbeat responses.
const rootEl = document.getElementById("root");
createRoot(rootEl).render(
  <BrowserRouter>
    <DndProvider backend={HTML5Backend}>
      <LanguageProvider>
        <AppRoutes />
      </LanguageProvider>
    </DndProvider>
  </BrowserRouter>
);
