import { lazy, StrictMode, Suspense } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/inter";
import "@fontsource/jetbrains-mono/400.css";
import "@fontsource/jetbrains-mono/500.css";
import "@fontsource/jetbrains-mono/600.css";
import "dockview/dist/styles/dockview.css";
import "./index.css";
import "./styles/dockview-obsidian.css";
import { App } from "./App";
import { applyUiDensity, readUiDensity } from "./lib/density";
import { parseDetachedModuleParams } from "./lib/tearoff";

applyUiDensity(readUiDensity());

const DetachedWindow = lazy(() =>
  import("./components/DetachedWindow").then((module) => ({ default: module.DetachedWindow })),
);

const rootEl = document.getElementById("root");
if (!rootEl) {
  throw new Error("Root element #root not found");
}

const detachParams = parseDetachedModuleParams(window.location.search);

createRoot(rootEl).render(
  <StrictMode>
    {detachParams ? (
      <Suspense fallback={null}>
        <DetachedWindow params={detachParams} />
      </Suspense>
    ) : (
      <App />
    )}
  </StrictMode>,
);
