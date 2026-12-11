import { useState, type SubmitEvent } from "react";
import { useLocation, useNavigate } from "react-router";
import { useAppDispatch, useAppSelector } from "@/app/hooks";
import {
  isActorRole,
  isSession,
  MIN_API_KEY_LENGTH,
  PORTAL_ROLES,
  selectSession,
  selectSessionNotice,
  signedIn,
} from "@/shared/session";
import { Alert } from "@/shared/ui/Alert";

const DEFAULT_REDIRECT = "/invoices";

function redirectTarget(state: unknown): string {
  const from = (state as { from?: unknown } | null)?.from;
  // Only same-app paths: never bounce to a URL smuggled in through history state.
  return typeof from === "string" && from.startsWith("/") && !from.startsWith("//")
    ? from
    : DEFAULT_REDIRECT;
}

export function SessionPage() {
  const dispatch = useAppDispatch();
  const navigate = useNavigate();
  const location = useLocation();
  const current = useAppSelector(selectSession);
  const notice = useAppSelector(selectSessionNotice);
  const [formError, setFormError] = useState<string | null>(null);

  function handleSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const field = (name: string) => {
      const value = form.get(name);
      return typeof value === "string" ? value.trim() : "";
    };
    const role = field("role");
    const session = { apiKey: field("apiKey"), actorId: field("actorId"), role };
    if (!isActorRole(role) || !isSession(session)) {
      setFormError(
        `Khóa API cần tối thiểu ${String(MIN_API_KEY_LENGTH)} ký tự; Actor ID gồm chữ, số và . _ : @ - (tối đa 64 ký tự).`,
      );
      return;
    }
    dispatch(signedIn(session));
    void navigate(redirectTarget(location.state), { replace: true });
  }

  return (
    <div className="centered-page">
      <form className="card" onSubmit={handleSubmit} aria-labelledby="session-title">
        <h1 id="session-title">Đăng nhập cổng duyệt AP</h1>
        {notice && (
          <Alert tone="warning" title="Phiên trước đã bị từ chối">
            {notice}
          </Alert>
        )}
        {formError && <Alert tone="danger" title={formError} />}
        <label>
          Portal API key
          <input
            name="apiKey"
            type="password"
            autoComplete="off"
            required
            minLength={MIN_API_KEY_LENGTH}
          />
        </label>
        <label>
          Actor ID
          <input name="actorId" required maxLength={64} defaultValue={current?.actorId ?? ""} />
        </label>
        <label>
          Vai trò
          <select name="role" defaultValue={current?.role ?? "CHECKER"}>
            {PORTAL_ROLES.map((role) => (
              <option key={role} value={role}>
                {role}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" data-variant="primary">
          Vào cổng duyệt
        </button>
        <span className="muted">
          Khóa chỉ nằm trong sessionStorage của tab này. Bản production thay bằng đăng nhập
          SSO/OIDC.
        </span>
      </form>
    </div>
  );
}
