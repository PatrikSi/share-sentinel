type ProgressState = "idle" | "active" | "complete" | "failed";

export function HonestProgress({
  label,
  state,
  toneClassName,
  value,
}: {
  label: string;
  state: ProgressState;
  toneClassName: string;
  value?: number;
}) {
  const determinateValue = typeof value === "number" && Number.isFinite(value) ? Math.max(0, Math.min(100, value)) : null;

  if (state === "complete") {
    return (
      <div aria-label={label} aria-valuemax={100} aria-valuemin={0} aria-valuenow={100} aria-valuetext="Complete" className="honest-progress-track" role="progressbar">
        <div aria-hidden="true" className={`h-full w-full rounded-full ${toneClassName}`} />
      </div>
    );
  }

  if (state === "failed") {
    if (determinateValue !== null) {
      return (
        <div
          aria-label={label}
          aria-valuemax={100}
          aria-valuemin={0}
          aria-valuenow={determinateValue}
          aria-valuetext={`Failed at ${determinateValue}%`}
          className="honest-progress-track"
          role="progressbar"
        >
          <div aria-hidden="true" className={`h-full rounded-full ${toneClassName}`} style={{ width: `${determinateValue}%` }} />
        </div>
      );
    }
    return <div aria-label={`${label}; failed`} className="honest-progress-track" role="status" />;
  }

  if (state === "active" && determinateValue !== null) {
    return (
      <div aria-label={label} aria-valuemax={100} aria-valuemin={0} aria-valuenow={determinateValue} className="honest-progress-track" role="progressbar">
        <div aria-hidden="true" className={`h-full rounded-full transition-[width] ${toneClassName}`} style={{ width: `${determinateValue}%` }} />
      </div>
    );
  }

  if (state === "active") {
    return (
      <div
        aria-label={label}
        aria-valuemax={100}
        aria-valuemin={0}
        aria-valuetext="In progress; completion percentage unavailable"
        className="honest-progress-track"
        role="progressbar"
      >
        <div aria-hidden="true" className={`honest-progress-indeterminate h-full rounded-full ${toneClassName}`} />
      </div>
    );
  }

  return (
    <div
      aria-label={`${label}; not started`}
      className="honest-progress-track"
      role="status"
    />
  );
}
