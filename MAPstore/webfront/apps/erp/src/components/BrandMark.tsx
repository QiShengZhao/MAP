/** Shared by the ERP shell and sign-in panel. */
export function BrandMark({ className = "h-9 w-9" }: { className?: string }) {
  return (
    <svg viewBox="0 0 36 36" aria-hidden="true" className={className}>
      <rect width="36" height="36" rx="10" fill="#3169F5" />
      <path d="M6 26V10h4.6L18 20l7.4-10H30v16h-5v-8.2L18 27l-7-9.2V26Z" fill="white" />
      <path d="M14 9.5h8l-4 5.4Z" fill="#8DE7FF" />
    </svg>
  );
}
