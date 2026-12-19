export interface ClinicInfo {
  id: string;
  name: string;
  timezone: string;
  local_today: string;
  target_date: string;
}

export interface Provider {
  id: string;
  name: string;
  speciality: string;
}

export interface ServiceItem {
  id: string;
  name: string;
  duration_minutes: number;
  fee_inr: number;
}

export interface Appointment {
  id: string;
  provider_id: string;
  provider_name: string;
  patient_name: string | null;
  patient_phone_e164: string;
  service_name: string;
  fee_inr: number;
  start_at: string;
  end_at: string;
  status: "CONFIRMED" | "CANCELLED" | "COMPLETED" | "NO_SHOW" | "RESCHEDULED";
}

export interface ChatMessage {
  id: string;
  direction: "INBOUND" | "OUTBOUND";
  body: string;
  external_message_id: string | null;
  created_at: string;
}

export interface Conversation {
  id: string;
  patient_id: string;
  patient_name: string | null;
  patient_phone_e164: string;
  channel: string;
  state: "ACTIVE" | "HUMAN_HANDOFF" | "CLOSED";
  handoff_reason: string | null;
  updated_at: string;
  messages: ChatMessage[];
}

export interface DeskOverview {
  clinic: ClinicInfo;
  providers: Provider[];
  services: ServiceItem[];
  appointments: Appointment[];
  conversations: Conversation[];
  handoff_count: number;
}

export interface WalkInRequest {
  provider_id: string;
  service_id: string;
  patient_name: string;
  patient_phone_e164: string;
  start_at: string;
}

export interface SimulatorSendRequest {
  body: string;
  patient_name?: string;
  phone_e164?: string;
}

export interface DeskActions {
  "appointments/walkin": [
    WalkInRequest,
    { appointment_id: string; status: "CONFIRMED" },
  ];
  "simulator/send": [
    SimulatorSendRequest,
    {
      conversation_id: string;
      message_id: string;
      job_id: string;
      status: "QUEUED";
    },
  ];
  [cancel: `appointments/${string}/cancel`]: [
    undefined,
    { appointment_id: string; status: "cancelled" },
  ];
  [state: `conversations/${string}/state`]: [
    { state: Conversation["state"] },
    Pick<Conversation, "id" | "state">,
  ];
  [reply: `conversations/${string}/reply`]: [
    { body: string },
    { message_id: string; channel: string; queued_for_delivery: boolean },
  ];
}

export type Mutate = <K extends keyof DeskActions>(
  path: K,
  payload: DeskActions[K][0],
) => Promise<DeskActions[K][1]>;

export interface PanelProps {
  data: DeskOverview;
  mutate: Mutate;
}
