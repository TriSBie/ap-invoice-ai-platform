import { Alert } from "@/shared/ui/Alert";

/** Shown when the portal server cannot say who is signed in: an outage, not a sign-out. */
export function StartupError() {
  return (
    <div className="centered-page">
      <div className="card">
        <Alert
          tone="danger"
          title="Không kết nối được tới máy chủ portal"
          action={
            <button
              type="button"
              onClick={() => {
                window.location.reload();
              }}
            >
              Thử lại
            </button>
          }
        >
          Kiểm tra mạng hoặc liên hệ quản trị viên nếu lỗi lặp lại.
        </Alert>
      </div>
    </div>
  );
}
