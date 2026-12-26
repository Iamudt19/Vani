import { useState } from "react";

type HandoffTicket = {
  id: number;
  session: string;
  at: number;
  department: string;
  reason: string;
  priority: string;
  owner: string;
  status: string;
  summary?: string;
  transfer?: string;
};

export function HandoffRoutingMap({
  queues,
  handoffs,
}: {
  queues: string[];
  handoffs: HandoffTicket[];
}) {
  const [selected, setSelected] = useState<string>("");
  const active = handoffs.filter((h) => h.status !== "Resolved");
  const visibleQueues = selected ? queues.filter((q) => q === selected) : queues;

  const height = Math.max(240, queues.length * 52 + 30);
  const startX = 118;
  const startY = height / 2;
  const endX = 310;

  return (
    <div className="routing-card">
      <div className="routing-head">
        <div>
          <span className="routing-eyebrow">Handoff paths</span>
          <h3>Knows when to route to your team</h3>
        </div>
        {selected ? (
          <button
            type="button"
            className="btn-chip"
            onClick={() => setSelected("")}
          >
            Show all queues
          </button>
        ) : (
          <span className="routing-caption">Click a queue to filter</span>
        )}
      </div>

      <svg
        className="routing-svg"
        viewBox={`0 0 540 ${height}`}
        role="img"
        aria-label="Handoff routing diagram from Vani Frontdesk to hospital departments"
      >
        {queues.map((queue, idx) => {
          const y = 38 + idx * 52;
          const qTickets = active.filter((h) => h.department === queue);
          const hasUrgent = qTickets.some((h) => h.priority === "Urgent");
          const isSelected = selected === queue;
          const midX = (startX + endX) / 2;
          const stroke = hasUrgent
            ? "#dc2626"
            : isSelected || qTickets.length > 0
              ? "#0f766e"
              : "#94a3b8";

          return (
            <g
              key={queue}
              className="routing-node"
              onClick={() => setSelected(isSelected ? "" : queue)}
              style={{ cursor: "pointer" }}
            >
              <path
                d={`M ${startX} ${startY} C ${midX} ${startY}, ${midX} ${y}, ${endX} ${y}`}
                fill="none"
                stroke={stroke}
                strokeWidth={hasUrgent || isSelected ? 2.4 : 1.5}
                strokeOpacity={selected && !isSelected ? 0.25 : 0.9}
              />
              <circle
                cx={endX}
                cy={y}
                r={7}
                fill={hasUrgent ? "#fee2e2" : qTickets.length > 0 ? "#dcf7ed" : "#fff"}
                stroke={stroke}
                strokeWidth={2}
              />
              <text
                x={endX + 16}
                y={y + 4}
                fill={selected && !isSelected ? "#94a3b8" : "#0f172a"}
                fontSize={13}
                fontWeight={isSelected || qTickets.length > 0 ? 700 : 500}
              >
                {queue}
              </text>
              <text
                x={522}
                y={y + 4}
                textAnchor="end"
                fill={hasUrgent ? "#dc2626" : "#64748b"}
                fontSize={12}
                fontWeight={600}
              >
                {qTickets.length > 0 ? `${qTickets.length} open` : "—"}
              </text>
            </g>
          );
        })}

        <circle cx={68} cy={startY} r={48} fill="#1f1630" />
        <text
          x={68}
          y={startY - 3}
          textAnchor="middle"
          fill="#ffffff"
          fontSize={13}
          fontWeight={700}
        >
          Vani
        </text>
        <text
          x={68}
          y={startY + 14}
          textAnchor="middle"
          fill="#cbd5e1"
          fontSize={10.5}
          fontWeight={500}
        >
          Frontdesk
        </text>
      </svg>

      <div className="routing-summary-grid">
        {visibleQueues.map((queue) => {
          const latest = active.find((h) => h.department === queue);
          return (
            <div
              key={queue}
              className={`routing-summary-card ${latest?.priority === "Urgent" ? "is-urgent" : ""}`}
            >
              <div className="routing-summary-top">
                <code>Summary to {queue}</code>
                <span className="queue-pill">
                  {latest ? latest.status : "Clear"}
                </span>
              </div>
              {latest ? (
                <div className="routing-summary-cols">
                  <div>
                    <span>Caller</span>
                    <strong>{latest.session}</strong>
                  </div>
                  <div>
                    <span>Reason</span>
                    <strong>{latest.reason}</strong>
                  </div>
                  <div>
                    <span>Note</span>
                    <strong>
                      {latest.summary ||
                        latest.transfer ||
                        "Handoff summary attached."}
                    </strong>
                  </div>
                </div>
              ) : (
                <p className="routing-empty">No open handoffs for this queue.</p>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
