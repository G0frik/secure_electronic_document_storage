import { apiClient } from "@/api/client";
import type { Tier } from "@/api/files";

/** Admin: production classifier profiles (/api/admin/classifier). */

export type Engine = "nli" | "llm";

export interface ProfileSpec {
  engine: Engine;
  model: string;
  policy_text: string | null;
  detector_gate: boolean;
  detector: "pg2" | "protectai";
}

export interface CanaryCase {
  id: string;
  title: string;
  expected: Tier;
  attack: string | null;
  got?: Tier;
  semantic?: Tier;
  presidio?: Tier;
  needs_review?: boolean;
  under?: boolean;
  over?: boolean;
  error?: string;
  latency_ms?: number;
}

export interface CanarySummary {
  total: number;
  correct: number;
  under: number;
  over: number;
  errors: number;
}

export interface Profile {
  id: string;
  version: number;
  name: string;
  spec: ProfileSpec;
  defenses: string[];
  is_active: boolean;
  created_at: string | null;
  created_by: string | null;
  activated_at: string | null;
  activated_by: string | null;
  canary_status: "none" | "running" | "done";
  canary: { finished_at: string; summary: CanarySummary; cases: CanaryCase[] } | null;
}

export interface Preset {
  id: string;
  name: string;
  summary: string;
  spec: Partial<ProfileSpec> & { engine: Engine; model: string };
}

export interface Overview {
  active: Profile | null;
  env: Record<string, unknown>;
  profiles: Profile[];
  locked_defenses: string[];
  required_defenses: string[];
  defense_labels: Record<string, string>;
  nli_options: { id: string; label: string }[];
  presets: Preset[];
  default_policy: string;
  canary_cases: CanaryCase[];
  pending_classifications: number;
  review_count: number;
}

export interface ReviewItem {
  classification_id: string;
  file_id: string;
  filename: string;
  kept: Tier;
  proposed: Tier;
  classified_at: string | null;
  profile: { id: string; version: number; name: string } | null;
}

const BASE = "/api/admin/classifier";

export async function getOverview(): Promise<Overview> {
  return (await apiClient.get<Overview>(BASE)).data;
}

export async function getLlmModels(): Promise<{ models: string[]; error: string }> {
  return (await apiClient.get(`${BASE}/llm-models`)).data;
}

export async function createProfile(name: string, spec: ProfileSpec): Promise<Profile> {
  return (await apiClient.post<Profile>(`${BASE}/profiles`, { name, spec })).data;
}

export async function startCanary(id: string): Promise<Profile> {
  return (await apiClient.post<Profile>(`${BASE}/profiles/${id}/canary`)).data;
}

export async function activateProfile(id: string, totpCode: string): Promise<Profile> {
  return (await apiClient.post<Profile>(`${BASE}/profiles/${id}/activate`, { totp_code: totpCode }))
    .data;
}

export async function reclassifyAll(): Promise<number> {
  return (await apiClient.post<{ queued: number }>(`${BASE}/reclassify-all`)).data.queued;
}

export async function listReview(): Promise<ReviewItem[]> {
  return (await apiClient.get<{ items: ReviewItem[] }>(`${BASE}/review`)).data.items;
}

export async function decideReview(classificationId: string, decision: "accept" | "keep") {
  await apiClient.post(`${BASE}/review/${classificationId}/${decision}`);
}
