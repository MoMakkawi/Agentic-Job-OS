export interface PaginationMeta {
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface JobSummary {
  id: number;
  job_id: string;
  source: string;
  title: string;
  company: string;
  location: string;
  contract_type: string;
  posted_date: string;
  url: string;
  language: string;
  status: string;
  match_score: number | null;
  tier: string | null;
  recommendation: string | null;
  work_mode: string | null;
  easy_apply: string;
  years_required: string;
  has_letter: boolean;
  is_new_scrape: boolean;
  fetched_at: string;
  last_seen_at: string;
  updated_at: string;
}

export interface JobCleaning {
  decision: string;
  category: string;
  reason: string;
  work_mode: string;
  language_summary: string;
  min_years: number | null;
  max_years: number | null;
  cleaned_at: string;
}

export interface JobEvaluation {
  stage: string;
  pre_score: number | null;
  final_score: number | null;
  tier: string;
  recommendation: string;
  confidence: number | null;
  subscores: Record<string, number>;
  strengths: string[];
  gaps: string[];
  missing_keywords: string[];
  caps: unknown[];
  model: string;
  evaluated_at: string;
}

export interface JobArtifact {
  id: number;
  artifact_type: string;
  file_path: string;
  language: string;
  provider: string;
  model: string;
  word_count: number;
  estimated_pages: number;
  revisions: number;
  grounding_warnings: string[];
  created_at: string;
}

export interface JobDetail extends JobSummary {
  description: string;
  match_reason: string;
  letter_path: string;
  required_languages: string;
  language_levels: string;
  times_seen: number;
  evaluated_at: string;
  duplicate_of: string;
  cleaning: JobCleaning | null;
  evaluation: JobEvaluation | null;
  artifacts: JobArtifact[];
}

export interface JobListResponse {
  items: JobSummary[];
  pagination: PaginationMeta;
}

export interface JobFilterIdsResponse {
  total: number;
  with_letter_count: number;
  without_letter_count: number;
  ids: number[];
}

export interface SortSpec {
  field: string;
  dir: 'asc' | 'desc';
}

export interface SourceCountItem {
  key: string;
  label: string;
  count: number;
}

export interface JobSummaryStats {
  total_active: number;
  new_scrape_count: number;
  high_match_count: number;
  easy_apply_count: number;
  drafted_count: number;
  applied_count: number;
  shortlisted_count: number;
  last_scrape_at: string | null;
  last_scrape_new: number;
  sources: SourceCountItem[];
}

export interface JobLetter {
  exists: boolean;
  filename: string;
  file_path: string;
  language: string;
  header: {
    full_name: string;
    phone: string;
    email: string;
    location: string;
    linkedin: string;
    github: string;
  };
  recipient: {
    company: string;
    team: string;
    location: string;
  };
  date_line: string;
  subject: string;
  paragraphs: string[];
  updated_at: string;
}

export interface ExecutionAccepted {
  status: string;
  execution_id: string | null;
  approval_id: string | null;
  agent_id: string | null;
  workflow_id: string | null;
  status_url: string;
  replayed: boolean;
  message: string | null;
  created_at: string;
}

export interface ExecutionStep {
  id: string;
  label: string;
  status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled';
  detail: string;
}

export interface ExecutionSourceStatus {
  key: string;
  label: string;
  status: 'pending' | 'running' | 'done' | 'warning';
  detail: string;
}

export interface ExecutionLogSnippet {
  ts: string;
  level: string;
  layer: string;
  message: string;
}

export interface ExecutionProgress {
  workflow_label: string;
  stage: string;
  stage_index: number;
  total_stages: number;
  stage_label: string;
  steps: ExecutionStep[];
  current_activity: string;
  sources: ExecutionSourceStatus[];
  counters: Record<string, number>;
  elapsed_sec: number;
  recent_lines: ExecutionLogSnippet[];
}

export interface ExecutionRecord {
  execution_id: string;
  kind: string;
  target_id: string;
  status: string;
  params: Record<string, unknown>;
  result: Record<string, unknown> | null;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
  progress?: ExecutionProgress | null;
}

export interface LogEntry {
  id: string;
  source: 'execution' | 'audit' | 'pipeline';
  execution_id: string | null;
  ts: string;
  level: string;
  layer: string;
  message: string;
  data: Record<string, unknown>;
}

export interface LogListResponse {
  items: LogEntry[];
  pagination: PaginationMeta;
}

export interface LogStats {
  total_24h: number;
  errors_warnings: number;
  active_swarm_runs: number;
  success_rate: number;
  sources: string[];
}

export interface TechHealthSourceItem {
  source: string;
  last_run: string;
  fetched: number;
  http_summary: string;
  status: string;
}

export interface TechHealthCVBuild {
  lang: string;
  tex_path: string;
  pdf_path: string;
  pdf_name: string;
  sha1: string;
  status: string;
}

export interface TechHealth {
  ok_count: number;
  total_count: number;
  checks: {
    sources: boolean;
    db_wal: boolean;
    ragarenn: boolean;
    cv_pdf: boolean;
  };
  sources: TechHealthSourceItem[];
  database: {
    path: string;
    size_mb: number;
    journal_mode: string;
    page_count: number;
    lock_status: string;
  };
  providers: {
    ragarenn: { status: string; detail: string; latency_ms: number | null };
    ollama: { model: string; status: string };
    graph: { status: string; detail: string };
  };
  cv_builds: TechHealthCVBuild[];
  timestamp: string;
}

export interface SwarmAgentNode {
  id: string;
  role: string;
  state: 'DONE' | 'RUNNING' | 'RETRY' | 'QUEUED';
  duration: string;
  task: string;
}

export interface SwarmStage {
  title: string;
  agents: SwarmAgentNode[];
}

export interface SwarmTopology {
  is_live: boolean;
  mode: 'active' | 'scaled' | 'idle';
  summary: string;
  orchestrator: string;
  run_label: string;
  stages: SwarmStage[];
}

export interface OutreachAttachment {
  kind: 'PDF' | 'DOCX' | 'FILE';
  filename: string;
  path: string;
  size_kb: number;
}

export interface OutreachTarget {
  target_key: string;
  company: string;
  target_role: string;
  recipient_email: string;
  to_addresses: string[];
  language: string;
  subject: string;
  body: string;
  source_url: string;
  hook: string;
  status: 'READY' | 'DRAFTED' | 'SENT';
  attachments: OutreachAttachment[];
  updated_at: string;
}

export interface CooldownLedgerEntry {
  id: number;
  company: string;
  recipient_email: string;
  days_left: number;
  drafted_at: string;
}

export interface OutreachOverview {
  from_email: string;
  provider_label: string;
  lookback_days: number;
  swarm: SwarmTopology;
  targets: OutreachTarget[];
  cooldown_ledger: CooldownLedgerEntry[];
}

export interface ConfigDocument {
  name: string;
  path: string;
  raw_yaml: string;
  parsed: Record<string, unknown>;
  valid: boolean;
  status_label: string;
}

export interface SecretItem {
  key: string;
  value: string;
}

export interface SecretsResponse {
  count: number;
  items: SecretItem[];
}
