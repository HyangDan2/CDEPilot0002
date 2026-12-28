import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { configureChaiWeb } from "@hd2lab/chai-web/config";

import { apiUrl } from "./micro/basePath";
import { installCsrfFetch } from "./micro/csrf";
import App from "./App";
import "./styles.css";

installCsrfFetch();

configureChaiWeb({
  resolveUrl: apiUrl,
  brand: { short: "Micro Agent", full: "Micro Agent Server" },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
