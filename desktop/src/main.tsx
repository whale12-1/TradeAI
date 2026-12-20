import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import { App } from "./App";
import { DetachedWindow } from "./components/DetachedWindow";
import { parseDetachParams } from "./lib/tearoff";

const rootEl = document.getElementById("root");
if (!rootEl) {
  throw new Error("Root element #root not found");
}

const detachParams = parseDetachParams(window.location.search);

createRoot(rootEl).render(
  <StrictMode>{detachParams ? <DetachedWindow params={detachParams} /> : <App />}</StrictMode>,
);
