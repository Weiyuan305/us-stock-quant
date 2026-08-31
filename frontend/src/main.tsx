import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./app/App";
import { RuntimeApiProvider } from "./app/ApiProvider";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <RuntimeApiProvider>
      <App />
    </RuntimeApiProvider>
  </StrictMode>,
);
