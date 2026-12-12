import { render } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { Provider } from "react-redux";
import { createMemoryRouter, RouterProvider } from "react-router";
import { setupStore } from "@/app/store";
import { RequireSession } from "@/features/session";
import type { Session } from "@/shared/session";
import { checkerSession } from "./fixtures";

interface RenderRouteOptions {
  /** Route pattern the page is mounted on, e.g. "/invoices/:invoiceId". */
  path: string;
  initialEntry: string;
  session?: Session | null;
}

/**
 * Renders one page behind the real session guard, with a fresh store and router per test.
 * "/session" renders a marker so redirects to sign-in are observable.
 */
export function renderRoute(
  Page: ComponentType,
  { path, initialEntry, session = checkerSession }: RenderRouteOptions,
) {
  const store = setupStore({ session: { current: session, notice: null } });
  const router = createMemoryRouter(
    [
      { path: "/session", element: <p>SIGN-IN PAGE</p> },
      { Component: RequireSession, children: [{ path, Component: Page }] },
    ],
    { initialEntries: [initialEntry] },
  );
  const user = userEvent.setup();
  render(
    <Provider store={store}>
      <RouterProvider router={router} />
    </Provider>,
  );
  return { store, router, user };
}
