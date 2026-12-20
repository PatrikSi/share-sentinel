export const DELIVERY_STATES = ["pending", "leased", "retry", "delivered", "dead", "cancelled"] as const;
export type DeliveryState = (typeof DELIVERY_STATES)[number];
export type NotificationKind = "webhook" | "email";
export type NotificationDestination = {
  id: string;
  label: string;
  kind: NotificationKind;
  target_hint: string;
  enabled: boolean;
  revision: number;
  created_at: string;
  updated_at: string;
};
export type NotificationStatus = {
  encryption_configured: boolean;
  webhook_configured: boolean;
  email_configured: boolean;
  dispatcher_healthy: boolean;
  dispatcher_last_seen_at: string | null;
  history_days: number;
  delivery_counts: Partial<Record<DeliveryState, number>>;
  semantics: "at_least_once";
  max_event_age_days: number;
};
export type NotificationDelivery = {
  id: string;
  event_id: string;
  destination_id: string;
  destination_label: string;
  kind: string;
  state: DeliveryState;
  attempts: number;
  redrives: number;
  revision: number;
  next_attempt_at: string;
  last_error_code: string | null;
  created_at: string;
  finished_at: string | null;
};
export type DeliveryPage = { items: NotificationDelivery[]; next_cursor: string | null };

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new Error("Notification service returned an invalid response. Reload before making changes.");
  return value as Record<string, unknown>;
}
function text(value: unknown, maximum = 2048): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= maximum;
}
function integer(value: unknown, minimum = 0): value is number {
  return Number.isSafeInteger(value) && (value as number) >= minimum;
}
function invalid(): never {
  throw new Error("Notification service returned an invalid response. Reload before making changes.");
}

export function destinationResponse(value: unknown): NotificationDestination {
  const row = object(value);
  if (
    !text(row.id, 100) ||
    !text(row.label, 120) ||
    !text(row.target_hint) ||
    !["webhook", "email"].includes(String(row.kind)) ||
    typeof row.enabled !== "boolean" ||
    !integer(row.revision, 1) ||
    !text(row.created_at, 100) ||
    !text(row.updated_at, 100)
  )
    invalid();
  return {
    id: row.id as string,
    label: row.label as string,
    kind: row.kind as NotificationKind,
    target_hint: row.target_hint as string,
    enabled: row.enabled as boolean,
    revision: row.revision as number,
    created_at: row.created_at as string,
    updated_at: row.updated_at as string,
  };
}
export function destinationsResponse(value: unknown): NotificationDestination[] {
  const data = object(value);
  if (!Array.isArray(data.items) || data.items.length > 20) invalid();
  return data.items.map(destinationResponse);
}
export function statusResponse(value: unknown): NotificationStatus {
  const data = object(value);
  for (const key of ["encryption_configured", "webhook_configured", "email_configured", "dispatcher_healthy"])
    if (typeof data[key] !== "boolean") invalid();
  if (
    data.semantics !== "at_least_once" ||
    !integer(data.history_days, 1) ||
    !integer(data.max_event_age_days, 1) ||
    (data.dispatcher_last_seen_at !== null && !text(data.dispatcher_last_seen_at, 100))
  )
    invalid();
  const counts = object(data.delivery_counts);
  if (
    Object.entries(counts).some(
      ([state, count]) => !DELIVERY_STATES.includes(state as DeliveryState) || !integer(count),
    )
  )
    invalid();
  return {
    encryption_configured: data.encryption_configured as boolean,
    webhook_configured: data.webhook_configured as boolean,
    email_configured: data.email_configured as boolean,
    dispatcher_healthy: data.dispatcher_healthy as boolean,
    dispatcher_last_seen_at: data.dispatcher_last_seen_at as string | null,
    history_days: data.history_days as number,
    delivery_counts: { ...counts } as NotificationStatus["delivery_counts"],
    semantics: "at_least_once",
    max_event_age_days: data.max_event_age_days as number,
  };
}
export function deliveriesResponse(value: unknown): DeliveryPage {
  const data = object(value);
  if (
    !Array.isArray(data.items) ||
    data.items.length > 50 ||
    (data.next_cursor !== null && !text(data.next_cursor, 100))
  )
    invalid();
  for (const value of data.items) {
    const row = object(value);
    if (
      ![
        "id",
        "event_id",
        "destination_id",
        "destination_label",
        "kind",
        "next_attempt_at",
        "created_at",
      ].every((key) => text(row[key])) ||
      !DELIVERY_STATES.includes(row.state as DeliveryState) ||
      !integer(row.revision, 1) ||
      !integer(row.attempts) ||
      (row.attempts as number) > 24 ||
      !integer(row.redrives) ||
      (row.redrives as number) > 2 ||
      (row.last_error_code !== null && !text(row.last_error_code, 100)) ||
      (row.finished_at !== null && !text(row.finished_at, 100))
    )
      invalid();
  }
  return {
    next_cursor: data.next_cursor as string | null,
    items: data.items.map((row) => ({
      id: row.id,
      event_id: row.event_id,
      destination_id: row.destination_id,
      destination_label: row.destination_label,
      kind: row.kind,
      state: row.state,
      attempts: row.attempts,
      redrives: row.redrives,
      revision: row.revision,
      next_attempt_at: row.next_attempt_at,
      last_error_code: row.last_error_code,
      created_at: row.created_at,
      finished_at: row.finished_at,
    })),
  };
}
export function oneTimeSigningSecret(value: unknown): string {
  const secret = object(value).signing_secret;
  if (
    typeof secret !== "string" ||
    secret.length < 32 ||
    secret.length > 256 ||
    !/^[\x21-\x7e]+$/.test(secret)
  ) {
    throw new Error(
      "The signing secret could not be displayed. Reload destinations and explicitly rotate this webhook's signing secret. Do not retry creation.",
    );
  }
  return secret;
}
export function redriveResponse(value: unknown, deliveryId: string): void {
  const row = object(value);
  if (
    row.id !== deliveryId ||
    row.state !== "retry" ||
    !integer(row.revision, 1) ||
    !integer(row.redrives, 1) ||
    (row.redrives as number) > 2
  )
    invalid();
}
export function notificationTime(value: string | null): string {
  const date = value ? new Date(value) : null;
  return date && !Number.isNaN(date.getTime()) ? date.toLocaleString() : "Not available";
}
export function mutationFailure(error: unknown, expectsSecret = false): { message: string; reload: boolean } {
  const status = error && typeof error === "object" && "status" in error ? error.status : null;
  const detail = error instanceof Error ? error.message : "The notification change could not be confirmed.";
  const sentence = /[.!?]$/.test(detail) ? detail : `${detail}.`;
  if (status === 409)
    return {
      message: `${sentence} Reload current configuration and delivery history before trying again.`,
      reload: true,
    };
  if (typeof status === "number" && status >= 400 && status < 500)
    return { message: detail, reload: status === 401 || status === 403 || status === 404 };
  return {
    message: `${sentence} The server may have applied the change. Reload destinations and delivery history.${expectsSecret ? " If the signing secret was not saved, explicitly rotate this webhook's secret." : ""} Do not repeat this request automatically.`,
    reload: true,
  };
}
