import type { MouseEventHandler, ReactNode } from "react";

// Dashboard icons: the legacy dashboard/icons.jsx SVG paths as components.
// Stroke icons get their stroke from CSS (currentColor), exactly like the
// legacy .btn svg / .lnk svg rules; the four rail icons (WhatsApp send,
// download, image, trash) are fill icons, as in the legacy SVG object.
function Stroke({ children }: { children: ReactNode }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

function Fill({ children }: { children: ReactNode }) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" focusable="false">
      {children}
    </svg>
  );
}

export const WaSendIcon = () => (
  <Fill>
    <path d="M17.5 14.4c-.3-.15-1.76-.87-2.03-.97-.27-.1-.47-.15-.67.15-.2.3-.77.97-.94 1.17-.17.2-.35.22-.65.07-.3-.15-1.26-.46-2.4-1.48-.89-.79-1.49-1.77-1.66-2.07-.17-.3-.02-.46.13-.61.13-.13.3-.35.45-.52.15-.17.2-.3.3-.5.1-.2.05-.37-.02-.52-.07-.15-.67-1.62-.92-2.22-.24-.58-.49-.5-.67-.51h-.57c-.2 0-.52.07-.8.37-.27.3-1.04 1.02-1.04 2.5 0 1.47 1.07 2.9 1.22 3.1.15.2 2.1 3.2 5.1 4.49.71.31 1.27.49 1.7.63.72.23 1.37.2 1.88.12.57-.09 1.76-.72 2.01-1.42.25-.7.25-1.29.17-1.42-.07-.13-.27-.2-.57-.35M12.05 21.79h-.01a9.87 9.87 0 0 1-5.03-1.38l-.36-.21-3.74.98 1-3.65-.24-.37a9.86 9.86 0 0 1-1.51-5.26c0-5.45 4.44-9.88 9.9-9.88a9.82 9.82 0 0 1 9.88 9.89c0 5.45-4.44 9.88-9.89 9.88m8.42-18.3A11.82 11.82 0 0 0 12.04 0C5.5 0 .16 5.34.16 11.9c0 2.1.55 4.14 1.59 5.94L.06 24l6.3-1.65a11.9 11.9 0 0 0 5.68 1.45h.01c6.55 0 11.89-5.34 11.89-11.9 0-3.18-1.24-6.16-3.47-8.41" />
  </Fill>
);

export const DownIcon = () => (
  <Fill>
    <path d="M12 16.5a1 1 0 0 1-.7-.29l-5-5a1 1 0 1 1 1.4-1.42L11 13.09V3a1 1 0 1 1 2 0v10.09l3.3-3.3a1 1 0 1 1 1.4 1.42l-5 5a1 1 0 0 1-.7.29M5 19a1 1 0 1 0 0 2h14a1 1 0 1 0 0-2z" />
  </Fill>
);

export const ImageIcon = () => (
  <Fill>
    <path d="M21 19V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2M8.5 13.5l2.5 3 3.5-4.5 4.5 6H5z" />
  </Fill>
);

export const TrashFillIcon = () => (
  <Fill>
    <path d="M9 3a1 1 0 0 0-1 1v1H4a1 1 0 1 0 0 2h16a1 1 0 1 0 0-2h-4V4a1 1 0 0 0-1-1zm-3 8a1 1 0 0 1 2 0v7a1 1 0 1 1-2 0zm5 0a1 1 0 0 1 2 0v7a1 1 0 1 1-2 0zm5 0a1 1 0 0 1 2 0v7a1 1 0 1 1-2 0zM6 7h12l-.85 12.14A2 2 0 0 1 15.16 21H8.84a2 2 0 0 1-1.99-1.86z" />
  </Fill>
);

export const RefreshIcon = () => (
  <Stroke>
    <path d="M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6" />
  </Stroke>
);

export const RetryDashIcon = () => (
  <Stroke>
    <path d="M3 12a9 9 0 1 0 2.64-6.36M3 3v6h6" />
  </Stroke>
);

export const CloseDashIcon = () => (
  <Stroke>
    <path d="M18 6 6 18M6 6l12 12" />
  </Stroke>
);

export const ChevLeftIcon = () => (
  <Stroke>
    <path d="m15 6-6 6 6 6" />
  </Stroke>
);

export const ChevRightIcon = () => (
  <Stroke>
    <path d="m9 6 6 6-6 6" />
  </Stroke>
);

export const PauseIcon = () => (
  <Fill>
    <rect x="6" y="4" width="4" height="16" rx="1" />
    <rect x="14" y="4" width="4" height="16" rx="1" />
  </Fill>
);

export const PlayDashIcon = () => (
  <Fill>
    <path d="M8 5.5v13l11-6.5z" />
  </Fill>
);

export const PlusDashIcon = () => (
  <Stroke>
    <path d="M12 5v14M5 12h14" />
  </Stroke>
);

export const CheckDashIcon = () => (
  <Stroke>
    <path d="m5 13 4 4L19 7" />
  </Stroke>
);

export const CheckAllIcon = () => (
  <Stroke>
    <rect x="3" y="3" width="18" height="18" rx="3" />
    <path d="m8.5 12 2.5 2.5 5-5" />
  </Stroke>
);

export const CheckNoneIcon = () => (
  <Stroke>
    <rect x="3" y="3" width="18" height="18" rx="3" />
  </Stroke>
);

export const StarIcon = () => (
  <Stroke>
    <path d="m12 2.5 2.9 5.9 6.6.9-4.8 4.6 1.2 6.5L12 17.4l-5.9 3 1.2-6.5L2.5 9.3l6.6-.9z" />
  </Stroke>
);

export const SendDashIcon = () => (
  <Stroke>
    <path d="m22 2-7 20-4-9-9-4z" />
    <path d="M22 2 11 13" />
  </Stroke>
);

export const PencilIcon = () => (
  <Stroke>
    <path d="M17 3a2.8 2.8 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5z" />
  </Stroke>
);

export const ListIcon = () => (
  <Stroke>
    <path d="M8 6h13M8 12h13M8 18h13" />
    <circle cx="4" cy="6" r="1.2" fill="currentColor" stroke="none" />
    <circle cx="4" cy="12" r="1.2" fill="currentColor" stroke="none" />
    <circle cx="4" cy="18" r="1.2" fill="currentColor" stroke="none" />
  </Stroke>
);

export const ClockIcon = () => (
  <Stroke>
    <circle cx="12" cy="12" r="9" />
    <path d="M12 7v5l3 2" />
  </Stroke>
);

export const GridIcon = () => (
  <Stroke>
    <rect x="3" y="3" width="7" height="7" rx="1" />
    <rect x="14" y="3" width="7" height="7" rx="1" />
    <rect x="3" y="14" width="7" height="7" rx="1" />
    <rect x="14" y="14" width="7" height="7" rx="1" />
  </Stroke>
);

export const SlidersIcon = () => (
  <Stroke>
    <path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h13M21 18h-1" />
    <circle cx="16" cy="6" r="2" />
    <circle cx="10" cy="12" r="2" />
    <circle cx="19" cy="18" r="2" />
  </Stroke>
);

export const CursorIcon = () => (
  <Stroke>
    <path d="m4 3 7 17 2.5-7.5L21 10z" />
  </Stroke>
);

export const FilmIcon = () => (
  <Stroke>
    <rect x="3" y="4" width="18" height="16" rx="2" />
    <path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4" />
  </Stroke>
);

export const StepBackIcon = () => (
  <Stroke>
    <path d="M19 20 9 12l10-8z" />
    <path d="M5 19V5" />
  </Stroke>
);

export const StepFwdIcon = () => (
  <Stroke>
    <path d="m5 4 10 8-10 8z" />
    <path d="M19 5v14" />
  </Stroke>
);

export const OctagonIcon = () => (
  <Stroke>
    <path d="M7.9 2h8.2L22 7.9v8.2L16.1 22H7.9L2 16.1V7.9z" />
    <path d="m9 9 6 6M15 9l-6 6" />
  </Stroke>
);

export const SearchIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
    <circle cx="11" cy="11" r="7" />
    <path d="m20 20-3.5-3.5" />
  </svg>
);

/** Icon-only button: the label stays as the hover tooltip + screen-reader
 *  name (the legacy setBtn). `count` adds the count badge. */
export function IconBtn(props: {
  icon: ReactNode;
  label: string;
  onClick?: MouseEventHandler<HTMLButtonElement>;
  className?: string;
  count?: number;
  disabled?: boolean;
  hidden?: boolean;
  type?: "button" | "submit";
  ariaPressed?: boolean;
}) {
  const className = props.className ?? "btn";
  const cls = className + (className.includes("btn") ? " icon" : "");
  return (
    <button
      type={props.type ?? "button"}
      className={cls}
      title={props.label}
      aria-label={props.label}
      aria-pressed={props.ariaPressed}
      onClick={props.onClick}
      disabled={props.disabled}
      hidden={props.hidden}
    >
      <span aria-hidden="true">{props.icon}</span>
      {props.count ? <span className="cnt">{props.count}</span> : null}
    </button>
  );
}

/** Text button whose label is an icon + text (legacy btn() with an icon). */
export function TextBtn(props: {
  icon?: ReactNode;
  label: string;
  onClick?: MouseEventHandler<HTMLButtonElement>;
  className?: string;
  count?: number;
  disabled?: boolean;
  hidden?: boolean;
}) {
  return (
    <button
      type="button"
      className={props.className ?? "lnk"}
      onClick={props.onClick}
      disabled={props.disabled}
      hidden={props.hidden}
    >
      {props.icon ? <span aria-hidden="true">{props.icon}</span> : null}
      {props.label}
      {props.count ? <span className="cnt">{props.count}</span> : null}
    </button>
  );
}

export const WifiIcon = () => (
  <Stroke>
    <path d="M5 12.5a10 10 0 0 1 14 0" />
    <path d="M8.5 16a5 5 0 0 1 7 0" />
    <circle cx="12" cy="19" r="1.4" fill="currentColor" stroke="none" />
  </Stroke>
);

export const PhoneIcon = () => (
  <Stroke>
    <rect x="7" y="2" width="10" height="20" rx="2" />
    <path d="M11 18h2" />
  </Stroke>
);

export const LinkIcon = () => (
  <Stroke>
    <path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7" />
    <path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7" />
  </Stroke>
);

export const ArrowUpRightIcon = () => (
  <Stroke>
    <path d="M7 17 17 7" />
    <path d="M8 7h9v9" />
  </Stroke>
);

export const SendPlaneIcon = () => (
  <Stroke>
    <path d="M22 2 11 13" />
    <path d="M22 2 15 22l-4-9-9-4z" />
  </Stroke>
);

export const InfoIcon = () => (
  <Stroke>
    <circle cx="12" cy="12" r="10" />
    <path d="M12 16v-4m0-4h.01" />
  </Stroke>
);

export const UsersIcon = () => (
  <Stroke>
    <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" />
    <circle cx="9" cy="7" r="4" />
    <path d="M23 21v-2a4 4 0 0 0-3-3.87" />
    <path d="M16 3.13a4 4 0 0 1 0 7.75" />
  </Stroke>
);

export const MessageIcon = () => (
  <Stroke>
    <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
  </Stroke>
);

export const VideoRectIcon = () => (
  <Stroke>
    <rect x="3" y="5" width="18" height="14" rx="2" />
    <path d="m10 9 5 3-5 3z" />
  </Stroke>
);

export const ChartIcon = () => (
  <Stroke>
    <path d="M3 3v18h18" />
    <path d="M7 15l4-6 4 3 5-8" />
  </Stroke>
);

export const CloudUploadIcon = () => (
  <Stroke>
    <path d="M16 16l-4-4-4 4M12 12v9" />
    <path d="M20.39 18.39A5 5 0 0 0 18 9h-1.26A8 8 0 1 0 3 16.3" />
  </Stroke>
);

export const RocketIcon = () => (
  <Stroke>
    <path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z" />
    <path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z" />
    <path d="M9 12H4s.55-3.03 2-4c1.62-1.08 5 0 5 0" />
    <path d="M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5" />
  </Stroke>
);

export const EyeIcon = () => (
  <Stroke>
    <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7z" />
    <circle cx="12" cy="12" r="3" />
  </Stroke>
);

export const RotateCcwIcon = () => (
  <Stroke>
    <path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
    <path d="M3 3v5h5" />
  </Stroke>
);

export const AlertCircleIcon = () => (
  <Stroke>
    <circle cx="12" cy="12" r="10" />
    <path d="M12 8v4m0 4h.01" />
  </Stroke>
);

export const CsvUploadIcon = () => (
  <Stroke>
    <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
    <path d="m17 8-5-5-5 5" />
    <path d="M12 3v12" />
  </Stroke>
);
