import { setupListeners } from "@reduxjs/toolkit/query";
import { StrictMode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { Provider } from "react-redux";
import { createBrowserRouter, RouterProvider } from "react-router";
import { appRoutes } from "@/app/routes";
import { StartupError } from "@/app/StartupError";
import { setupStore } from "@/app/store";
import { fetchCurrentSession } from "@/features/session";
import "@/styles/global.css";

async function bootstrap(root: Root) {
  let current;
  try {
    current = await fetchCurrentSession();
  } catch (error) {
    console.error(error);
    root.render(<StartupError />);
    return;
  }
  const store = setupStore({ session: { current, notice: null } });
  // Enables refetchOnFocus / refetchOnReconnect declared on baseApi.
  setupListeners(store.dispatch);
  const router = createBrowserRouter(appRoutes);
  root.render(
    <StrictMode>
      <Provider store={store}>
        <RouterProvider router={router} />
      </Provider>
    </StrictMode>,
  );
}

const container = document.getElementById("root");
if (!container) throw new Error("index.html is missing the #root element");
void bootstrap(createRoot(container));
