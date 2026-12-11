import { isRouteErrorResponse, Link, useRouteError } from "react-router";
import { Alert } from "@/shared/ui/Alert";

/** Router-level fallback: unknown URLs, failed lazy chunks, render errors. No stack traces. */
export function RouteErrorPage() {
  const error = useRouteError();
  const notFound = isRouteErrorResponse(error) && error.status === 404;

  return (
    <div className="centered-page">
      <Alert
        tone={notFound ? "warning" : "danger"}
        title={notFound ? "Không tìm thấy trang" : "Trang gặp lỗi khi hiển thị"}
        action={<Link to="/">Về trang chính</Link>}
      >
        {!notFound && <span>Tải lại trang; nếu vẫn lỗi, gửi thời điểm xảy ra cho IT.</span>}
      </Alert>
    </div>
  );
}
