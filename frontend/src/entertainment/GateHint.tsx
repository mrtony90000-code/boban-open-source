import type { Gate } from "./profile-draft";
import "./gateHint.css";

/**
 * Scroll to and focus an element by id; used by every “去处理” jump. Inside a modal the
 * search stays in that modal (the page under it can hold the same persona report).
 */
export function jumpTo(id?: string, from?: Element | null) {
  if (!id) return;
  const scope = from?.closest('[aria-modal="true"]');
  const node = scope ? scope.querySelector<HTMLElement>(`#${CSS.escape(id)}`) : document.getElementById(id);
  if (!node) return;
  node.scrollIntoView?.({ behavior: "smooth", block: "center" });
  const focusable = node.matches("button,select,input,textarea,a[href]")
    ? node
    : node.querySelector<HTMLElement>("button:not(:disabled),select,input,textarea");
  (focusable as HTMLElement | null)?.focus?.({ preventScroll: true });
}

/**
 * “还差什么”：a blocked action says what is missing and offers a one-click jump.
 * onAction wins over the default jumpTo(target) for gates that need a page change.
 */
export function GateHint({
  title = "还差",
  gates,
  onAction,
  tone = "warn",
}: {
  title?: string;
  gates: Gate[];
  onAction?: (gate: Gate) => void;
  tone?: "warn" | "info";
}) {
  if (!gates.length) return null;
  return (
    <div className={`gate-hint ${tone}`} role="status" aria-label={title}>
      <b>
        {title}
        {gates.length > 1 ? ` ${gates.length} 步` : ""}：
      </b>
      <ul>
        {gates.map((gate) => (
          <li key={gate.key}>
            <span>{gate.text}</span>
            {gate.action && (
              <button
                type="button"
                className="gate-jump"
                onClick={(event) =>
                  onAction ? onAction(gate) : jumpTo(gate.target, event.currentTarget)
                }
              >
                {gate.action} →
              </button>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
