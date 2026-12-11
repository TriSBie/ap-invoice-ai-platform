import { setupListeners } from "@reduxjs/toolkit/query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Provider } from "react-redux";
import { createBrowserRouter, RouterProvider } from "react-router";
import { appRoutes } from "@/app/routes";
import { setupStore } from "@/app/store";
import { loadSession } from "@/shared/session";
import "@/styles/global.css";

const store = setupStore({ session: { current: loadSession(), notice: null } });
// Enables refetchOnFocus / refetchOnReconnect declared on baseApi.
setupListeners(store.dispatch);

const router = createBrowserRouter(appRoutes);

const container = document.getElementById("root");
if (!container) throw new Error("index.html is missing the #root element");

createRoot(container).render(
  <StrictMode>
    <Provider store={store}>
      <RouterProvider router={router} />
    </Provider>
  </StrictMode>,
);
