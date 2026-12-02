// A small line icon for each source system on the data page, drawn in currentColor so it follows the
// theme. Systems are matched by their catalog id, or by the label the key-format table uses.

const PATHS: Record<string, JSX.Element> = {
  // A bank building: pediment, four columns, base.
  core_banking: (
    <>
      <path d="M3 9.5 12 4l9 5.5" />
      <path d="M4 10h16" />
      <path d="M6 10v7M10 10v7M14 10v7M18 10v7" />
      <path d="M3.5 20h17M4.5 17.5h15" />
    </>
  ),
  // A payment card with its stripe and chip.
  cards: (
    <>
      <rect x="3" y="5.5" width="18" height="13" rx="2" />
      <path d="M3 9.5h18" />
      <path d="M6.5 14.5h4" />
    </>
  ),
  // A house, for home, personal and renovation loans.
  lending: (
    <>
      <path d="M4 11 12 4.5 20 11" />
      <path d="M6 9.5V20h12V9.5" />
      <path d="M10 20v-5h4v5" />
    </>
  ),
  // Two arrows: money going out, money coming in.
  payments: (
    <>
      <path d="M4 8h14M14.5 4.5 18 8l-3.5 3.5" />
      <path d="M20 16H6M9.5 12.5 6 16l3.5 3.5" />
    </>
  ),
  // Two people: the customer relationship.
  crm: (
    <>
      <circle cx="9" cy="8.5" r="3" />
      <path d="M3.5 19.5c.6-3.2 2.8-5 5.5-5s4.9 1.8 5.5 5" />
      <circle cx="16.5" cy="9.5" r="2.4" />
      <path d="M16 14.6c2.3.1 4 1.7 4.5 4.4" />
    </>
  ),
  // A shield with a tick.
  insurance: (
    <>
      <path d="M12 3.5 19 6v5.5c0 4.3-3 7.6-7 9-4-1.4-7-4.7-7-9V6z" />
      <path d="m8.8 12 2.2 2.2 4.2-4.4" />
    </>
  ),
  // One document holding everything: the consolidated customer view.
  state: (
    <>
      <path d="M6 3.5h8.5L19 8v12.5H6z" />
      <path d="M14 3.5V8.5h5" />
      <path d="M9 12h7M9 15h7M9 18h4" />
    </>
  ),
};

const BY_LABEL: Record<string, string> = {
  "Core banking": "core_banking",
  Cards: "cards",
  Lending: "lending",
  Payments: "payments",
  CRM: "crm",
  Insurance: "insurance",
  Tapstate: "state",
  "Tapstate view": "state",
};

// Pick the icon id for a system: its catalog id when known, else its English label.
export function iconFor(idOrLabel: string): string | null {
  if (PATHS[idOrLabel]) return idOrLabel;
  return BY_LABEL[idOrLabel] ?? null;
}

export default function SystemIcon({ id, size = 20 }: { id: string; size?: number }) {
  const key = iconFor(id);
  if (!key) return null;
  return (
    <svg className="sysicon" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      {PATHS[key]}
    </svg>
  );
}
