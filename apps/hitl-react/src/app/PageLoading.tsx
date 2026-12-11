/** Shown while the first lazy route module of a cold page load is still downloading. */
export function PageLoading() {
  return (
    <p className="centered-page muted" role="status">
      Đang tải…
    </p>
  );
}
