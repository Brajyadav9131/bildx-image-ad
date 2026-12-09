import { useEffect, useState } from "react";
import { timeAgo } from "../format";
import type { Generation } from "../types";
import { isActive } from "../types";
import { StatusPill } from "./StatusPill";

interface Props {
  items: Generation[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}

export function HistoryRail({ items, selectedId, onSelect }: Props) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(t);
  }, []);
  const active = items.filter((g) => isActive(g.status)).length;

  return (
    <aside className="history card" aria-label="Your generations">
      <header className="history__header">
        <h2>Generations</h2>
        {active > 0 && <span className="badge badge--blue">{active} running</span>}
      </header>
      {items.length === 0 ? (
        <p className="history__empty">Ads you generate in this browser appear here. Several can run at once.</p>
      ) : (
        <ul className="history__list">
          {items.map((g) => (
            <li key={g.id}>
              <button
                type="button"
                className={`history-item${g.id === selectedId ? " history-item--on" : ""}`}
                onClick={() => onSelect(g.id)}
                aria-current={g.id === selectedId}
              >
                <span className={`history-item__thumb history-item__thumb--${g.input.aspect_ratio.replace(":", "x")}`}>
                  {g.image_url ? <img src={g.image_url} alt="" loading="lazy" /> : <span className={`thumb-state thumb-state--${g.status}`} />}
                </span>
                <span className="history-item__text">
                  <span className="history-item__title">{g.copy?.headline ?? g.input.product_name}</span>
                  <span className="history-item__sub">
                    {g.input.product_name} · {timeAgo(g.created_at, now)}
                  </span>
                  <StatusPill status={g.status} compact />
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </aside>
  );
}
