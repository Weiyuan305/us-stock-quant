import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./app/App";
import { RuntimeApiProvider } from "./app/ApiProvider";
import { signalFrontendReady } from "./desktop/ready";
import { DesktopOnboardingGate } from "./features/onboarding/OnboardingPage";
import "./styles/onboarding.css";

const desktop = "__TAURI_INTERNALS__" in window;

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <RuntimeApiProvider>
      {desktop ? <DesktopOnboardingGate><App /></DesktopOnboardingGate> : <App />}
    </RuntimeApiProvider>
  </StrictMode>,
);

if (desktop) void signalFrontendReady().catch(() => undefined);
