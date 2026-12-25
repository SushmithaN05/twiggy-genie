import React from "react";

export function GenieLogo({
  size = 34,
  className = "",
}: {
  size?: number;
  className?: string;
}) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 48 48"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-label="Twiggy Genie logo"
    >
      <defs>
        <linearGradient id="tg-bg" x1="0" y1="0" x2="48" y2="48" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#4C1D95" />
          <stop offset="100%" stopColor="#2E1065" />
        </linearGradient>
        <linearGradient id="tg-lamp" x1="12" y1="24" x2="38" y2="38" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#FDBA74" />
          <stop offset="55%" stopColor="#F97316" />
          <stop offset="100%" stopColor="#EA580C" />
        </linearGradient>
      </defs>
      {/* Rounded purple badge */}
      <rect x="2" y="2" width="44" height="44" rx="14" fill="url(#tg-bg)" />
      {/* Genie magic steam swirl */}
      <path
        d="M23 23.5C23 19.5 29 18.8 29 14.5C29 11.4 26.2 9.5 23.2 10.2C20.8 10.8 19.8 13 21.1 14.8"
        stroke="#FDE68A"
        strokeWidth="2.6"
        strokeLinecap="round"
      />
      {/* Tiny sparkles */}
      <path
        d="M34 11L34.9 13.1L37 14L34.9 14.9L34 17L33.1 14.9L31 14L33.1 13.1L34 11Z"
        fill="#FDBA74"
      />
      <circle cx="15.5" cy="14.5" r="1.6" fill="#FDE68A" />
      {/* Original magic food lamp / serving cloche */}
      <path
        d="M11 28.5C11 27.1 12.1 26 13.5 26H16.5L18.5 23.5H27.5L29.5 26H35.5C37.4 26 39 24.7 39 23C39 22.4 39.5 22 40.1 22.1C40.7 22.2 41 22.9 40.9 23.7C40.5 27.2 37.9 29.8 34.5 30.3C32.9 33.4 28.7 35.5 23.5 35.5C17.8 35.5 13.3 33 12 29.7C11.4 29.5 11 29 11 28.5Z"
        fill="url(#tg-lamp)"
      />
      {/* Lamp base */}
      <path
        d="M19 35.5H28L29.2 38.5H17.8L19 35.5Z"
        fill="#FDBA74"
      />
      {/* Friendly little smile highlight */}
      <path
        d="M20.2 30.2C21.5 31.6 25.5 31.6 26.8 30.2"
        stroke="#2E1065"
        strokeWidth="2"
        strokeLinecap="round"
      />
    </svg>
  );
}
