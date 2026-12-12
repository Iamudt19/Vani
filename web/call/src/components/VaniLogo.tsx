import React from "react";

interface VaniLogoProps {
  variant?: "hero" | "header";
  isLive?: boolean;
  speaking?: boolean;
  onClick?: () => void;
  title?: string;
}

export function VaniLogo({
  variant = "header",
  isLive = false,
  speaking = false,
  onClick,
  title,
}: VaniLogoProps) {
  const isHero = variant === "hero";

  return (
    <div
      className={`vani-logo ${isHero ? "vani-logo-hero" : "vani-logo-header"} ${
        isLive ? "is-live" : ""
      } ${speaking ? "is-speaking" : ""}`}
      onClick={onClick}
      role={onClick ? "button" : undefined}
      tabIndex={onClick ? 0 : undefined}
      title={title}
      onKeyDown={
        onClick
          ? (e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                onClick();
              }
            }
          : undefined
      }
    >
      {/* Stepped architectural "V" + live acoustic waveform mark */}
      <svg
        className="vani-mark"
        viewBox="0 0 88 64"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        aria-hidden="true"
      >
        {/* Left descending stepped architectural wing */}
        <rect className="vani-step vani-step-1" x="6" y="10" width="16" height="14" rx="1.5" fill="currentColor" />
        <rect className="vani-step vani-step-2" x="16" y="24" width="16" height="14" rx="1.5" fill="currentColor" />
        <rect className="vani-step vani-step-3" x="28" y="38" width="18" height="16" rx="1.5" fill="currentColor" />

        {/* Right ascending stepped bridge */}
        <rect className="vani-step vani-step-4" x="44" y="24" width="16" height="14" rx="1.5" fill="currentColor" />
        <rect className="vani-step vani-step-5" x="56" y="10" width="16" height="14" rx="1.5" fill="currentColor" />

        {/* Live acoustic / voice pulse bars integrated cleanly beside the stepped crest */}
        <rect className="vani-wave vani-wave-1" x="76" y="24" width="4.5" height="16" rx="2.25" fill="currentColor" />
        <rect className="vani-wave vani-wave-2" x="82.5" y="16" width="4.5" height="30" rx="2.25" fill="currentColor" />
        <circle className="vani-pulse-dot" cx="14" cy="48" r="4.5" fill="#0f766e" />
      </svg>

      <div className="vani-wordmark-wrap">
        <span className="vani-wordmark">Vani</span>
      </div>
    </div>
  );
}
