import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { Provider } from "react-redux";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, it } from "vitest";
import { setupStore } from "@/app/store";
import { selectSession, selectSessionNotice } from "@/shared/session";
import { checkerSession, errorEnvelope } from "@/test/fixtures";
import { server } from "@/test/server";
import { SessionPage } from "./SessionPage";

const LOGIN_URL = "/auth/login";

function renderSignIn(from = "/invoices/42") {
  const store = setupStore();
  const router = createMemoryRouter(
    [
      { path: "/session", Component: SessionPage },
      { path: "/invoices/:invoiceId", element: <p>INVOICE PAGE</p> },
    ],
    { initialEntries: [{ pathname: "/session", state: { from } }] },
  );
  render(
    <Provider store={store}>
      <RouterProvider router={router} />
    </Provider>,
  );
  return { store, user: userEvent.setup() };
}

describe("SessionPage", () => {
  it("signs in through the BFF and returns to the page the user asked for", async () => {
    let body: unknown;
    let csrf: string | null = null;
    server.use(
      http.post(LOGIN_URL, async ({ request }) => {
        body = await request.json();
        csrf = request.headers.get("X-Portal-CSRF");
        return HttpResponse.json(checkerSession);
      }),
    );
    const { store, user } = renderSignIn();

    await user.type(screen.getByLabelText("Tên đăng nhập"), " Checker.Binh ");
    await user.type(screen.getByLabelText("Mật khẩu"), "correct horse battery");
    await user.click(screen.getByRole("button", { name: "Đăng nhập" }));

    expect(await screen.findByText("INVOICE PAGE")).toBeInTheDocument();
    expect(body).toEqual({ username: "checker.binh", password: "correct horse battery" });
    expect(csrf).toBe("1");
    expect(selectSession(store.getState())).toEqual(checkerSession);
  });

  it("shows a wrong password as a form error, not as an ended session", async () => {
    server.use(
      http.post(LOGIN_URL, () =>
        HttpResponse.json(errorEnvelope("INVALID_CREDENTIALS", "Invalid username or password"), {
          status: 401,
        }),
      ),
    );
    const { store, user } = renderSignIn();

    await user.type(screen.getByLabelText("Tên đăng nhập"), "checker.binh");
    await user.type(screen.getByLabelText("Mật khẩu"), "wrong");
    await user.click(screen.getByRole("button", { name: "Đăng nhập" }));

    expect(await screen.findByText("Sai tên đăng nhập hoặc mật khẩu.")).toBeInTheDocument();
    expect(selectSession(store.getState())).toBeNull();
    expect(selectSessionNotice(store.getState())).toBeNull();
  });
});
