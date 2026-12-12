import type { SubmitEvent } from "react";
import { useLocation, useNavigate } from "react-router";
import { useAppDispatch, useAppSelector } from "@/app/hooks";
import { toApiError } from "@/shared/api/apiError";
import { selectSessionNotice, signedIn } from "@/shared/session";
import { Alert } from "@/shared/ui/Alert";
import { ApiErrorAlert } from "@/shared/ui/ApiErrorAlert";
import { useLoginMutation } from "./authApi";

const DEFAULT_REDIRECT = "/invoices";

function redirectTarget(state: unknown): string {
  const from = (state as { from?: unknown } | null)?.from;
  // Only same-app paths: never bounce to a URL smuggled in through history state.
  return typeof from === "string" && from.startsWith("/") && !from.startsWith("//")
    ? from
    : DEFAULT_REDIRECT;
}

function textField(form: FormData, name: string): string {
  const value = form.get(name);
  return typeof value === "string" ? value : "";
}

export function SessionPage() {
  const dispatch = useAppDispatch();
  const navigate = useNavigate();
  const location = useLocation();
  const notice = useAppSelector(selectSessionNotice);
  const [login, { isLoading, error }] = useLoginMutation();
  const wrongCredentials = error !== undefined && toApiError(error).status === 401;

  async function handleSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const credentials = {
      username: textField(form, "username").trim().toLowerCase(),
      password: textField(form, "password"),
    };
    try {
      const session = await login(credentials).unwrap();
      dispatch(signedIn(session));
      void navigate(redirectTarget(location.state), { replace: true });
    } catch {
      // The mutation's error state renders below.
    }
  }

  return (
    <div className="centered-page">
      <form
        className="card"
        onSubmit={(event) => void handleSubmit(event)}
        aria-labelledby="session-title"
      >
        <h1 id="session-title">Đăng nhập cổng duyệt AP</h1>
        {notice && !error && (
          <Alert tone="warning" title="Phiên đăng nhập đã kết thúc">
            {notice}
          </Alert>
        )}
        {wrongCredentials && <Alert tone="danger" title="Sai tên đăng nhập hoặc mật khẩu." />}
        {error && !wrongCredentials && <ApiErrorAlert error={error} />}
        <label>
          Tên đăng nhập
          <input name="username" autoComplete="username" required maxLength={64} />
        </label>
        <label>
          Mật khẩu
          <input
            name="password"
            type="password"
            autoComplete="current-password"
            required
            maxLength={256}
          />
        </label>
        <button type="submit" data-variant="primary" disabled={isLoading}>
          {isLoading ? "Đang đăng nhập…" : "Đăng nhập"}
        </button>
        <span className="muted">
          Phiên nằm trong cookie httpOnly do máy chủ portal quản lý; trình duyệt không giữ khóa API.
        </span>
      </form>
    </div>
  );
}
