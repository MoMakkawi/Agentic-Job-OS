import type {
  ConfigDocument,
  ExecutionAccepted,
  ExecutionRecord,
  JobDetail,
  JobFilterIdsResponse,
  JobLetter,
  JobListResponse,
  JobSummaryStats,
  LogListResponse,
  LogStats,
  OutreachOverview,
  SecretItem,
  SecretsResponse,
  TechHealth,
  TechHealthCVBuild,
} from '../types/api';

const TOKEN_STORAGE_KEY = 'jobos_api_token';

export function getStoredToken(): string {
  try {
    return localStorage.getItem(TOKEN_STORAGE_KEY) || '';
  } catch {
    return '';
  }
}

export function setStoredToken(token: string): void {
  try {
    if (token.trim()) {
      localStorage.setItem(TOKEN_STORAGE_KEY, token.trim());
    } else {
      localStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // ignore storage errors
  }
}

export class ApiClientError extends Error {
  status: number;
  code: string;
  retryAfterSec: number | null;

  constructor(message: string, status: number, code = 'API_ERROR', retryAfterSec: number | null = null) {
    super(message);
    this.status = status;
    this.code = code;
    this.retryAfterSec = retryAfterSec;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getStoredToken();
  const headers: Record<string, string> = {
    ...(init.body ? { 'Content-Type': 'application/json' } : {}),
    ...(init.headers as Record<string, string> | undefined),
  };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  const resp = await fetch(`/api/v1${path}`, { ...init, headers });
  if (!resp.ok) {
    let message = `Request failed (${resp.status})`;
    let code = 'HTTP_ERROR';
    const rawRetry = resp.headers.get('Retry-After');
    const parsedRetry = rawRetry ? Number(rawRetry) : NaN;
    const retryAfterSec = Number.isFinite(parsedRetry) && parsedRetry > 0 ? parsedRetry : null;
    try {
      const data = await resp.json();
      if (data?.error?.message) {
        message = data.error.message;
        code = data.error.code || code;
      } else if (data?.detail) {
        message = String(data.detail);
      }
    } catch {
      // ignore parse errors
    }
    throw new ApiClientError(message, resp.status, code, retryAfterSec);
  }
  return (await resp.json()) as T;
}

async function approveIfNeeded(accepted: ExecutionAccepted): Promise<ExecutionAccepted> {
  if (accepted.status === 'pending_approval' && accepted.approval_id) {
    await request(`/approvals/${accepted.approval_id}/approve`, {
      method: 'POST',
      body: JSON.stringify({ note: 'Owner approved from dashboard' }),
    });
  }
  return accepted;
}

export const api = {
  // System & Tech Health
  getTechHealth(live = false): Promise<TechHealth> {
    return request(`/system/tech-health${live ? '?live=true' : ''}`);
  },
  rebuildCvs(): Promise<{ cv_builds: TechHealthCVBuild[] }> {
    return request('/system/cv/rebuild', { method: 'POST' });
  },
  stopAll(): Promise<{ cancelled_executions: string[]; stopped_cli_runs: Record<string, unknown> }> {
    return request('/system/stop', { method: 'POST' });
  },
  async downloadExcel(): Promise<void> {
    const token = getStoredToken();
    const headers: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};
    const resp = await fetch('/api/v1/system/export/download', { headers });
    if (!resp.ok) {
      throw new ApiClientError(`Export failed (${resp.status})`, resp.status);
    }
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'agentic_job_os_export.xlsx';
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },

  // Jobs
  getJobsSummary(): Promise<JobSummaryStats> {
    return request('/jobs/summary');
  },
  listJobs(params: Record<string, string | number | boolean | undefined>): Promise<JobListResponse> {
    const sp = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== '' && v !== 'all') {
        sp.set(k, String(v));
      }
    }
    const qs = sp.toString();
    return request(`/jobs${qs ? `?${qs}` : ''}`);
  },
  listJobIds(params: Record<string, string | number | boolean | undefined>): Promise<JobFilterIdsResponse> {
    const sp = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== '' && v !== 'all') {
        sp.set(k, String(v));
      }
    }
    const qs = sp.toString();
    return request(`/jobs/ids${qs ? `?${qs}` : ''}`);
  },
  getJob(jobId: string | number): Promise<JobDetail> {
    return request(`/jobs/${encodeURIComponent(String(jobId))}`);
  },
  updateJobStatus(jobId: string | number, status: string): Promise<JobDetail> {
    return request(`/jobs/${encodeURIComponent(String(jobId))}/status`, {
      method: 'PATCH',
      body: JSON.stringify({ status }),
    });
  },
  getJobLetter(jobId: string | number): Promise<JobLetter> {
    return request(`/jobs/${encodeURIComponent(String(jobId))}/letter`);
  },
  saveJobLetter(
    jobId: string | number,
    payload: {
      recipient_company: string;
      recipient_team: string;
      recipient_location: string;
      date_line: string;
      subject: string;
      paragraphs: string[];
      language?: string;
    },
  ): Promise<JobLetter> {
    return request(`/jobs/${encodeURIComponent(String(jobId))}/letter`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
  },

  // Workflows & Agents
  async runWorkflow(workflowId: string, params: Record<string, unknown> = {}): Promise<ExecutionAccepted> {
    const res = await request<ExecutionAccepted>(`/workflows/${encodeURIComponent(workflowId)}/run`, {
      method: 'POST',
      body: JSON.stringify({ params }),
    });
    return approveIfNeeded(res);
  },
  async runAgent(agentId: string, params: Record<string, unknown> = {}): Promise<ExecutionAccepted> {
    const res = await request<ExecutionAccepted>(`/agents/${encodeURIComponent(agentId)}/run`, {
      method: 'POST',
      body: JSON.stringify({ params }),
    });
    return approveIfNeeded(res);
  },
  listExecutions(params: { status?: string; limit?: number } = {}): Promise<{ items: ExecutionRecord[] }> {
    const sp = new URLSearchParams();
    if (params.status) sp.set('status', params.status);
    if (params.limit) sp.set('limit', String(params.limit));
    return request(`/executions?${sp.toString()}`);
  },
  getExecution(executionId: string): Promise<ExecutionRecord> {
    return request(`/executions/${encodeURIComponent(executionId)}`);
  },
  getExecutionLogs(executionId: string, limit = 30): Promise<LogListResponse> {
    return request(`/executions/${encodeURIComponent(executionId)}/logs?limit=${limit}`);
  },
  cancelExecution(executionId: string): Promise<{ execution_id: string; status: string; message: string; stopped: boolean }> {
    return request(`/executions/${encodeURIComponent(executionId)}/cancel`, {
      method: 'POST',
    });
  },

  // Outreach
  getOutreach(): Promise<OutreachOverview> {
    return request('/outreach');
  },
  sendOutreach(payload: {
    company: string;
    target_role?: string;
    recipient_email: string;
    to_addresses?: string[];
    subject: string;
    body: string;
    language?: string;
    source_url?: string;
    hook?: string;
    attachment_paths?: string[];
  }): Promise<{ status: string; message_id: string; provider: string; company: string; recipient_email: string }> {
    return request('/outreach/send', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },
  discardOutreach(company: string, recipient_email: string): Promise<{ status: string; target_key: string }> {
    return request('/outreach/discard', {
      method: 'POST',
      body: JSON.stringify({ company, recipient_email }),
    });
  },
  loadOutreachJson(drafts?: Record<string, unknown>[]): Promise<OutreachOverview> {
    return request('/outreach/load-json', {
      method: 'POST',
      body: JSON.stringify({ drafts: drafts ?? null, clear_discarded: true }),
    });
  },

  // Logs
  getLogStats(): Promise<LogStats> {
    return request('/logs/stats');
  },
  listLogs(params: Record<string, string | number | undefined>): Promise<LogListResponse> {
    const sp = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== '' && v !== 'all') {
        sp.set(k, String(v));
      }
    }
    const qs = sp.toString();
    return request(`/logs${qs ? `?${qs}` : ''}`);
  },

  // Optional Saved Views sync (graceful 404 fallback handled by caller)
  listSavedViews(): Promise<{ items: unknown[] }> {
    return request('/views');
  },
  saveSavedViews(items: unknown[]): Promise<{ items: unknown[] }> {
    return request('/views', {
      method: 'PUT',
      body: JSON.stringify({ items }),
    });
  },

  // Config & Secrets
  getConfig(name: string): Promise<ConfigDocument> {
    return request(`/config/${encodeURIComponent(name)}`);
  },
  saveConfig(name: string, payload: { raw_yaml?: string; parsed?: Record<string, unknown> }): Promise<ConfigDocument> {
    return request(`/config/${encodeURIComponent(name)}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
  },
  getSecrets(): Promise<SecretsResponse> {
    return request('/config/secrets');
  },
  saveSecrets(items: SecretItem[]): Promise<SecretsResponse> {
    return request('/config/secrets', {
      method: 'PUT',
      body: JSON.stringify({ items }),
    });
  },
};
