import { screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { selectSession } from "@/shared/session";
import { renderRoute } from "@/test/renderRoute";
import { server } from "@/test/server";
import { AppLayout } from "./AppLayout";

describe("AppLayout sign-out", () => {
  it("ends the session on the BFF before leaving the portal", async () => {
    let logoutCalls = 0;
    server.use(
      http.post("/auth/logout", () => {
        logoutCalls += 1;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const { store, user } = renderRoute(AppLayout, {
      path: "/invoices",
      initialEntry: "/invoices",
    });

    await user.click(screen.getByRole("button", { name: "Đăng xuất" }));

    expect(await screen.findByText("SIGN-IN PAGE")).toBeInTheDocument();
    expect(logoutCalls).toBe(1);
    expect(selectSession(store.getState())).toBeNull();
  });

  it("stays signed in and says so when the BFF cannot end the session", async () => {
    server.use(http.post("/auth/logout", () => HttpResponse.error()));
    const { store, user } = renderRoute(AppLayout, {
      path: "/invoices",
      initialEntry: "/invoices",
    });

    await user.click(screen.getByRole("button", { name: "Đăng xuất" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Đăng xuất thất bại");
    expect(selectSession(store.getState())).not.toBeNull();
  });
});
