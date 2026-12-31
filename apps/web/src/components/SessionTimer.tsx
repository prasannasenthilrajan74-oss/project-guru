import { useEffect, useRef, useState } from "react";
import { IconClock } from "./Icons";

const SESSION_TIMEOUT_SECONDS = 15 * 60;
const SESSION_WARNING_SECONDS = 60;

const formatCountdown = (seconds: number): string => {
  const safe = Math.max(0, seconds);
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
};

interface SessionTimerProps {
  token: string;
  userId: string;
  onSignOut: () => void;
  onAutoSignOutMessage: (msg: string) => void;
}

/**
 * Isolated inactivity countdown & warning dialog so the 1-second tick
 * never triggers full-app React re-renders.
 */
export function SessionTimer({ token, userId, onSignOut, onAutoSignOutMessage }: SessionTimerProps) {
  const [remainingSeconds, setRemainingSeconds] = useState(SESSION_TIMEOUT_SECONDS);
  const lastActivityRef = useRef<number>(Date.now());
  const onSignOutRef = useRef(onSignOut);
  const onMsgRef = useRef(onAutoSignOutMessage);
  onSignOutRef.current = onSignOut;
  onMsgRef.current = onAutoSignOutMessage;

  function resetSessionTimer() {
    lastActivityRef.current = Date.now();
    setRemainingSeconds(SESSION_TIMEOUT_SECONDS);
  }

  useEffect(() => {
    if (!token || !userId) return;
    lastActivityRef.current = Date.now();
    setRemainingSeconds(SESSION_TIMEOUT_SECONDS);

    let lastThrottle = 0;
    const onActivity = () => {
      const now = Date.now();
      if (now - lastThrottle < 1000) return;
      lastThrottle = now;
      const elapsed = Math.floor((now - lastActivityRef.current) / 1000);
      const remaining = SESSION_TIMEOUT_SECONDS - elapsed;
      if (remaining > SESSION_WARNING_SECONDS) {
        lastActivityRef.current = now;
      }
    };

    const events: (keyof WindowEventMap)[] = ["mousemove", "keydown", "click", "scroll", "touchstart"];
    for (const ev of events) {
      window.addEventListener(ev, onActivity, { passive: true });
    }

    const timerId = window.setInterval(() => {
      const elapsed = Math.floor((Date.now() - lastActivityRef.current) / 1000);
      const remaining = Math.max(0, SESSION_TIMEOUT_SECONDS - elapsed);
      setRemainingSeconds(remaining);
      if (remaining === 0) {
        window.clearInterval(timerId);
        onSignOutRef.current();
        onMsgRef.current("You were signed out automatically after 15 minutes of inactivity.");
      }
    }, 1000);

    return () => {
      window.clearInterval(timerId);
      for (const ev of events) {
        window.removeEventListener(ev, onActivity);
      }
    };
  }, [token, userId]);

  return (
    <>
      <button
        type="button"
        className={`session-timer-pill ${remainingSeconds <= 120 ? "warning" : ""}`}
        onClick={resetSessionTimer}
        title="Auto sign-out countdown due to inactivity. Click to reset timer."
        aria-label={`Auto sign-out in ${formatCountdown(remainingSeconds)}. Click to reset.`}
      >
        <IconClock size={16} />
        <span>{formatCountdown(remainingSeconds)}</span>
      </button>

      {remainingSeconds <= SESSION_WARNING_SECONDS && (
        <div className="modal-backdrop" role="alertdialog" aria-modal="true" aria-labelledby="timeout-dialog-title">
          <div className="modal-card">
            <h3 id="timeout-dialog-title">Signing Out Soon</h3>
            <p className="confirm-dialog-message">
              For your security, you will be signed out automatically in{" "}
              <strong>
                {remainingSeconds} second{remainingSeconds === 1 ? "" : "s"}
              </strong>{" "}
              due to inactivity.
            </p>
            <div className="confirm-dialog-actions">
              <button type="button" className="secondary-button" onClick={onSignOut}>
                Sign Out Now
              </button>
              <button type="button" className="primary-button" onClick={resetSessionTimer} autoFocus>
                Stay Signed In
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
