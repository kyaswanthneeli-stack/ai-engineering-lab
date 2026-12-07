const el = (id) => document.getElementById(id);
const historyKey = 'repopilot-recent-runs';
const terminal = (state) => state === 'completed' || state === 'failed';
const stageNames = {
  queued: 'Request accepted',
  resolving_base_sha: 'Reading issue and pinning the commit',
  dispatching_github_actions: 'Starting GitHub Actions',
  polling_github_actions: 'Waiting for the workflow',
  github_actions_queued: 'GitHub Actions is queued',
  github_actions_in_progress: 'GitHub Actions is generating and testing the fix',
  downloading_evidence: 'Validating the report artifact',
  verified_in_sandbox: 'Verified in restricted Docker',
  failed_verification: 'Verification did not pass',
  interrupted: 'Service restarted',
  inspecting_repository: 'Inspecting the pinned Python project',
  baseline_tests: 'Running the original suite in Docker',
  model_proposal: 'Requesting a patch and reproduction',
  sandbox_verification: 'Verifying the proposal in Docker',
  cancelled: 'Cancelled by the operator',
};
let history = [];
try {
  const saved = JSON.parse(sessionStorage.getItem(historyKey) || '[]');
  if (Array.isArray(saved)) history = saved.filter((entry) => /^[a-f0-9]{16}$/.test(entry.id));
} catch {
  // Runs remain available during this page visit if storage is disabled.
}
let active = null;
let generation = 0;
let configured = false;
let operatorMode = false;

function updateHistory() {
  const select = el('run-history');
  const previous = select.value;
  select.replaceChildren(new Option('Select a run', ''));
  history.forEach((entry) => {
    select.add(new Option(`${entry.repo || ''}#${entry.issue} · ${entry.status} · ${entry.id}`, entry.id));
  });
  select.value = active?.id || previous;
  try {
    if (!operatorMode) sessionStorage.setItem(historyKey, JSON.stringify(history));
  } catch {
    // Session storage is optional.
  }
}

function showError(message = '') {
  el('error-text').textContent = message;
  el('error-text').hidden = !message;
}

async function request(path, options = {}) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || `Server returned HTTP ${response.status}`);
  }
  return response;
}

request('/health').then((response) => response.json()).then((health) => {
  operatorMode = health.operator_mode === true;
  configured = (operatorMode ? health.model_configured : health.github_actions_configured) &&
    (health.operator_token_configured ?? health.auth_required);
  el('health-pill').textContent = configured ? (operatorMode ? 'Operator model configured' : 'GitHub Actions configured') : 'Operator setup required';
  if (operatorMode) {
    el('runner-title').textContent = 'RepoPilot Python Operator';
    el('issue-label').textContent = 'Authorized public GitHub issue URL';
    el('history-label').textContent = 'Saved operator runs';
    el('issue-url').value = '';
    el('authorize-row').hidden = false;
    el('authorize-issue').required = true;
    el('load-history').hidden = false;
    el('submit-btn').textContent = 'Run Docker Verification';
    history = [];
    updateHistory();
  }
  el('submit-btn').disabled = !configured;
}).catch(() => { el('health-pill').textContent = 'Health check failed'; });

function headers(run) {
  const result = { 'X-RepoPilot-Token': el('access-token').value.trim() };
  if (run && !operatorMode) result['X-Job-Token'] = run.token;
  return result;
}

function testText(test) {
  if (!test || test.status === 'not_run') return test?.summary || 'No test output yet';
  const count = Number.isInteger(test.count) ? ` · ${test.count} tests reported` : '';
  return `${test.status.replace('exit_', 'Exit ')}${count}\n${test.summary}`;
}

function render(run, job) {
  el('status-card').hidden = false;
  el('status-text').textContent = job.status;
  el('stage-text').textContent = stageNames[job.stage] || job.stage.replaceAll('_', ' ');
  el('progress').value = Math.max(0, Math.min(100, Number(job.progress) || 0));
  el('baseline-text').textContent = testText(job.baseline_tests);
  el('before-text').textContent = testText(job.before_tests);
  el('after-text').textContent = testText(job.after_tests);
  el('patch-preview').textContent = job.patch || (terminal(job.status) ? 'No model patch available' : 'Awaiting model patch');
  const regressions = job.evidence?.independent_regression;
  el('independent-card').hidden = !regressions?.outcome;
  el('independent-text').textContent = regressions?.after?.output || regressions?.error || '';
  const setup = job.evidence?.setup;
  el('setup-text').hidden = !setup;
  if (setup) el('setup-text').textContent = `Pinned ${job.base_sha} · ${setup.framework} · ${setup.test_files} test files`;
  el('cancel-run').hidden = !operatorMode || terminal(job.status);
  const files = job.evidence?.context_files || [];
  el('context-text').hidden = !files.length;
  el('context-text').textContent = `Source files inspected: ${files.join(', ')}`;
  const link = el('workflow-link');
  link.hidden = !Number.isSafeInteger(job.workflow_run_id);
  if (!link.hidden) {
    link.href = `https://github.com/kyaswanthneeli-stack/ai-engineering-lab/actions/runs/${job.workflow_run_id}`;
  }
  const failed = [job.failure_category, job.failed_stage].filter(Boolean).join(' · ').replaceAll('_', ' ');
  showError([failed, job.error].filter(Boolean).join('. '));
  run.status = job.status;
  updateHistory();
  el('dl-md').disabled = !terminal(job.status);
  el('dl-json').disabled = !terminal(job.status);
  el('dl-diff').disabled = !terminal(job.status) || !job.patch;
}

async function poll(run, id, failures = 0) {
  try {
    const response = await fetch(`/api/jobs/${run.id}`, { headers: headers(run) });
    if (id !== generation) return;
    if ([401, 403, 404].includes(response.status)) {
      showError('Run unavailable. Check the operator token and whether this deployment retained the run.');
      return;
    }
    if (!response.ok) throw new Error('Could not read run status');
    const job = await response.json();
    if (id !== generation) return;
    render(run, job);
    if (!terminal(job.status)) setTimeout(() => poll(run, id), 3000);
  } catch {
    if (id !== generation) return;
    showError(failures < 3 ? 'Connection interrupted. Retrying…' : 'Connection interrupted. Reopen the run to resume.');
    if (failures < 3) setTimeout(() => poll(run, id, failures + 1), 5000);
  }
}

function openRun(run) {
  active = run;
  const id = ++generation;
  el('status-card').hidden = true;
  showError();
  poll(run, id);
}

el('load-history').addEventListener('click', async () => {
  try {
    const response = await request('/api/jobs', { headers: headers() });
    const data = await response.json();
    history = data.jobs.map(job => ({id: job.job_id, issue: job.issue_number, repo: job.repo, status: job.status}));
    updateHistory();
    showError();
  } catch (error) {
    showError(error.message);
  }
});

el('cancel-run').addEventListener('click', async () => {
  if (!operatorMode || !active) return;
  try {
    await request(`/api/jobs/${active.id}/cancel`, { method: 'POST', headers: headers() });
    showError('Cancellation requested. The active bounded step will finish before the worker stops.');
  } catch (error) {
    showError(error.message);
  }
});

el('open-run').addEventListener('click', () => {
  const run = history.find((item) => item.id === el('run-history').value);
  if (!run) return showError('Select a run to open.');
  if (!el('access-token').value.trim()) return showError('Enter the operator access token to open a run.');
  openRun(run);
});

el('run-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  generation += 1;
  el('submit-btn').disabled = true;
  el('status-card').hidden = true;
  showError();
  try {
    const response = await request('/api/jobs', {
      method: 'POST',
      headers: { ...headers(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ issue_url: el('issue-url').value.trim(), ...(operatorMode ? { authorized: el('authorize-issue').checked } : {}) }),
    });
    const job = await response.json();
    const run = { id: job.job_id, token: operatorMode ? undefined : job.job_token, issue: job.issue_number, repo: operatorMode ? job.repo : undefined, status: job.status };
    history = [run, ...history.slice(0, 19)];
    openRun(run);
    render(run, job);
  } catch (error) {
    showError(error.message);
  } finally {
    el('submit-btn').disabled = !configured;
  }
});

async function downloadReport(format) {
  if (!active) return;
  const run = active;
  try {
    const response = await request(`/api/jobs/${run.id}/report?format=${format}`, { headers: headers(run) });
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = url;
    link.download = `repopilot-${run.id}.${format}`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) {
    showError(error.message);
  }
}

updateHistory();
el('dl-md').addEventListener('click', () => downloadReport('md'));
el('dl-json').addEventListener('click', () => downloadReport('json'));
el('dl-diff').addEventListener('click', () => downloadReport('diff'));
