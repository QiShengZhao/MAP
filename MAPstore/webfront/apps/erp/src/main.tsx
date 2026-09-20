import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter } from "react-router-dom";
import { I18nProvider } from "@shop/shared";
import { API_BASE, STORAGE_KEY } from "./config";
import { App } from "./App";
import { CommerceAuthProvider } from "./commerceAuth";
import { ToastProvider } from "./components/ui";
import "./index.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      staleTime: 10_000,
      refetchOnWindowFocus: true,
      refetchOnReconnect: true,
    },
  },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <CommerceAuthProvider storageKey={STORAGE_KEY} baseUrl={API_BASE}>
        <I18nProvider>
          <ToastProvider>
            <BrowserRouter basename={import.meta.env.BASE_URL}>
              <App />
            </BrowserRouter>
          </ToastProvider>
        </I18nProvider>
      </CommerceAuthProvider>
    </QueryClientProvider>
  </StrictMode>,
);
